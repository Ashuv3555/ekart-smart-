"""BULK IMPORT - 50k se 1 lakh tracking IDs background me search karke
app ke "All Shipments" data me daalna.

Smart Search ka bulk tab 3000 IDs tak hi hai (nginx ka 60 s hard timeout).
Ye module un list ke liye hai jo 50k-100k ho:

  * user list paste karta hai (ya .txt file upload karta hai)
  * list PRIVATE folder me ek file me save hoti hai
  * background job chunk by chunk TMS se multi-track karta hai
    (chunk 1000 - status / items / COD / hub / pincode)
  * har chunk ke baad data/shipments.json me MERGE hota hai, isliye
    "All Shipments" me turant dikhta hai
  * progress PRIVATE state file me checkpoint hota hai - app har 45 min
    restart hota hai (host 60-min limit), isliye boot par job apne aap
    resume ho jaata hai

Optional phase 2: per-ID customer detail (naam / address / pincode).
Ye BAHUT slow hai (~1.7 IDs/s), isliye default OFF hai - sirf chahiye to
checkbox se on karo.

Files (PRIVATE - gitignored):
    private/bulk_import_ids.txt      original list (one ID per line)
    private/bulk_import_found.txt    multi-phase me mila hua IDs
    private/bulk_import_state.json   checkpoint + counters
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
STATE_FILE = os.path.join(PRIVATE_DIR, "bulk_import_state.json")
IDS_FILE = os.path.join(PRIVATE_DIR, "bulk_import_ids.txt")
FOUND_FILE = os.path.join(PRIVATE_DIR, "bulk_import_found.txt")

# 1000 IDs ek multi-track call me - relay ka batch limit 15 ke andar hai
MULTI_CHUNK = int(os.environ.get("EKART_IMPORT_CHUNK", "1000"))
# Relay priority lane ka naam (admin Stop ke baad release karte hain)
LANE = "bulk-import"
# ⚠️ (07-Dec) DURABLE admin-stop flag (separate file - state JSON se safe)
FLAG = "bulk-import.stopped"
DETAIL_WORKERS = int(os.environ.get("EKART_IMPORT_WORKERS", "6"))
DETAIL_BATCH = int(os.environ.get("EKART_IMPORT_BATCH", "100"))
DETAIL_TIMEOUT = int(os.environ.get("EKART_IMPORT_DETAIL_TIMEOUT", "90"))
CKPT_EVERY = int(os.environ.get("EKART_IMPORT_CKPT", "1"))
RELOAD_EVERY = int(os.environ.get("EKART_IMPORT_RELOAD_EVERY", "10000"))

# ek list me kitne IDs max
MAX_IDS = int(os.environ.get("EKART_IMPORT_MAX_IDS", "200000"))

_lock = threading.Lock()
_run_lock = threading.Lock()
_cancel = threading.Event()


# ── file helpers ─────────────────────────────────────────────────────────
def _stamp():
    return isttime.stamp()


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_state():
    d = _read(STATE_FILE, {})
    return d if isinstance(d, dict) else {}


def _write_state(d):
    d["updated"] = _stamp()
    return _write_json(STATE_FILE, d)


def _write_lines(path, ids):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(ids))
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip()]
    except Exception:
        return []


# ── ID parsing ───────────────────────────────────────────────────────────
def parse_ids(raw):
    """Raw text / list se clean tracking-ID list (unique, order me).

    CSV / TXT / pasted text - sab chalega. Har line me pehla token ID hai
    (agle columns ignore).

    TSV (Excel ka "Copy as tab separated") me bhi sirf pehla column (ID)
    lete hain - baaki columns (bag, hub, ...) ignore.
    """
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        text = str(raw or "")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" not in text and "\t" in text:
            # ek hi line me tab se alag IDs (Excel ka paste)
            parts = text.split("\t")
        else:
            parts = text.split("\n")
    out = []
    seen = set()
    for p in parts:
        # pehla whitespace/comma-separated token hi ID hai
        t = str(p or "").strip().split(",")[0].split("\t")[0].strip()
        t = t.strip("\"' ")
        if not t or t.lower() in ("tracking_id", "trackingid", "awb", "id",
                                  "shipment_id", "shipmentid"):
            continue
        # number-only rows (Excel ne tracking ID ko number bana diya)
        if t.isdigit() and len(t) < 8:
            continue
        if len(t) < 6 or len(t) > 40:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= MAX_IDS:
            break
    return out


# ── status ───────────────────────────────────────────────────────────────
def status():
    """Import ka current state (counts + phase)."""
    st = _read_state()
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
    st.setdefault("status", "idle")          # idle|running|paused|done|error
    # App restart ho gaya to state file me "running" likha reh jaata hai par
    # koi thread nahi hota - use "paused" dikhao taaki user Resume kare.
    if st.get("status") == "running" and not st["running"]:
        try:
            _upd = isttime.parse(st.get("updated"))
            _stale = (time.time() - _upd) > 30
        except Exception:
            _stale = True
        if _stale:
            st["status"] = "paused"
            st["phase"] = "paused"
            if not st.get("error"):
                st["error"] = ("the app restarted while the import was "
                               "running - press Resume to continue from the "
                               "same point")
    st.setdefault("phase", "idle")           # multi|detail|done
    st.setdefault("total", 0)
    st.setdefault("multi_done", 0)
    st.setdefault("multi_found", 0)
    st.setdefault("detail_done", 0)
    st.setdefault("errors", 0)
    st.setdefault("cursor_multi", 0)
    st.setdefault("cursor_detail", 0)
    st.setdefault("with_detail", False)
    st.setdefault("saved_new", 0)
    st.setdefault("saved_updated", 0)
    st["state_file"] = STATE_FILE
    # pending list bhejne ki zaroorat nahi - bahut bada ho sakta hai
    st.pop("pending", None)
    return st


# ── start / cancel ───────────────────────────────────────────────────────
def start(ids, with_detail=False, replace=False):
    """Import shuru karo. `ids` = list of tracking IDs."""
    ids = list(ids or [])
    if not ids:
        return {"ok": False, "error": "No tracking IDs to import"}
    if len(ids) > MAX_IDS:
        return {"ok": False,
                "error": "Too many IDs - maximum %d at a time" % MAX_IDS}
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "import": status()}

    _cancel.clear()
    _write_lines(IDS_FILE, ids)
    # found list reset (naya import)
    _write_lines(FOUND_FILE, [])
    st = {
        "status": "running", "phase": "multi",
        "started": _stamp(), "updated": _stamp(),
        "total": len(ids), "cursor_multi": 0, "cursor_detail": 0,
        "multi_done": 0, "multi_found": 0, "detail_done": 0,
        "errors": 0, "saved_new": 0, "saved_updated": 0,
        "with_detail": bool(with_detail),
        "replace": bool(replace),
        "finished": "", "error": "",
    }
    _write_state(st)
    job_id = jobs.start(_run, kind="bulk-import",
                        meta={"total": len(ids),
                              "with_detail": bool(with_detail)})
    return {"ok": True, "job_id": job_id, "total": len(ids),
            "with_detail": bool(with_detail), "import": status()}


def cancel():
    """Chalu job ko rok do (state 'paused' ho jayega).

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
        flags.set_flag(FLAG, True, note="admin stopped the bulk-import queue")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    return {"ok": True, "import": status()}


def resume():
    """Paused job ko wapas chalao (list file se)."""
    st = _read_state()
    # ⚠️ State file me "running" likha reh jaata hai jab app restart ho jaye.
    # Sirf tab "already" bolo jab SACH me koi thread chal raha ho - warna
    # Resume button kabhi kaam hi nahi karta.
    if st.get("status") == "running" and _run_lock.locked():
        return {"ok": True, "already": True, "import": status()}
    if st.get("status") == "running":
        st = dict(st)
        st["status"] = "paused"
    ids = _read_lines(IDS_FILE)
    if not ids:
        return {"ok": False, "error": "Nothing to resume"}
    st = dict(st)
    st["status"] = "running"
    st["error"] = ""
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)          # durable flag hatao
    except Exception:
        pass
    _cancel.clear()
    job_id = jobs.start(_run, kind="bulk-import",
                        meta={"total": st.get("total") or len(ids),
                              "resumed": True})
    return {"ok": True, "job_id": job_id, "import": status()}


def clear():
    """Import state + list files hatao (data nahi hatta - sirf history)."""
    _cancel.set()
    for p in (STATE_FILE, IDS_FILE, FOUND_FILE):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    return {"ok": True}


# ── worker ───────────────────────────────────────────────────────────────
def _detail_one(sid):
    t0 = time.time()
    try:
        dt = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False,
                             owner="bulk-import")
    except Exception as e:
        dt = {"_error": "%s: %s" % (type(e).__name__, e)}
    return sid, (dt or {}), round(time.time() - t0, 1)


def _run(progress):
    """Background job body - multi phase (+ optional detail phase)."""
    with _run_lock:
        st = _read_state()
        if not st or st.get("status") in (None, "idle"):
            return {"skipped": "no import state"}
        try:
            ids = _read_lines(IDS_FILE)
            if not ids:
                st["status"] = "error"
                st["error"] = "the ID list file is missing"
                _write_state(st)
                return {"error": st["error"]}
            if st.get("total") != len(ids):
                st["total"] = len(ids)
            _phase_multi(st, ids, progress)
            if st.get("with_detail") and not _cancel.is_set():
                _phase_detail(st, progress)
            if _cancel.is_set():
                st["status"] = "paused"
                st["error"] = "cancelled by admin"
                st["admin_stopped"] = True
            elif (st.get("cursor_multi", 0) >= len(ids)
                    and (not st.get("with_detail")
                         or (st.get("cursor_detail", 0) >=
                             len(_read_lines(FOUND_FILE))
                             # ⚠️ (09-Dec) failed detail IDs abhi baaki
                             # hain to job "done" NAHI hona chahiye -
                             # unke customer contact abhi store nahi hue.
                             and not (st.get("detail_failed") or [])))):
                st["status"] = "done"
                st["phase"] = "done"
                st["finished"] = _stamp()
            else:
                st["status"] = "paused"
                _err = st.get("error") or ""
                if not _err.lower().startswith("the relay"):
                    _err = "relay/TMS unavailable - %s pending" % _err
                st["error"] = _err
            _write_state(st)
            try:
                store.reload()
            except Exception:
                pass
            return {"total": st.get("total"), "multi_done": st.get("multi_done"),
                    "multi_found": st.get("multi_found"),
                    "detail_done": st.get("detail_done"),
                    "errors": st.get("errors"),
                    "status": st.get("status")}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            _write_state(st)
            raise
        finally:
            # ⚠️ (09-Dec) Relay lane LEAK: job khatam hone par lane
            #    release nahi hota tha -> priority file 20 min (TTL) tak
            #    "bulk-import" ko hold karti rahi. Har web search 8 s extra
            #    wait karta tha (budget khatam -> TIMEOUT error).
            try:
                tms.release_priority(LANE)
            except Exception:
                pass


def _phase_multi(st, ids, progress):
    """Chunk by chunk multi-track -> merge into shipments.json."""
    cur = int(st.get("cursor_multi") or 0)
    if cur >= len(ids):
        st["phase"] = "detail"
        _write_state(st)
        return
    st["phase"] = "multi"
    _write_state(st)
    # ⚠️ (09-Dec) pehle se likhe IDs ka set - duplicate append nahi hoga
    _seen = set(_read_lines(FOUND_FILE))
    found_file = open(FOUND_FILE, "a", encoding="utf-8")
    try:
        while cur < len(ids):
            if _cancel.is_set():
                break
            # ── VPN laptop worker online hai? ───────────────────────────
            # Laptop offline ho to har chunk 4-5 minute wait karke fail
            # hota hai (relay pe request atak jaati hai). Isliye pehle
            # check karo - worker wapas aayega to job khud chalega.
            w = tms.worker_online()
            if not w.get("ok"):
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = (
                    "the VPN laptop worker is not available (%s) - the import "
                    "is paused and your ID list is safe. It continues "
                    "automatically when the worker is back."
                    % (w.get("reason") or "offline"))
                st["updated"] = _stamp()
                _write_state(st)
                print("[IMPORT] paused at %d - %s" % (cur, st["error"]),
                      flush=True)
                break
            chunk = ids[cur:cur + MULTI_CHUNK]
            try:
                recs = tms.multi_track(chunk, chunk=MULTI_CHUNK, timeout=280,
                                       stop_check=_cancel.is_set,
                                       owner="bulk-import")
            except Exception as e:
                st["errors"] = st.get("errors", 0) + len(chunk)
                st["error"] = "%s: %s" % (type(e).__name__, e)
                _write_state(st)
                print("[IMPORT] chunk failed at %d: %s" % (cur, e), flush=True)
                break
            if recs:
                saved = ingest.merge_shipments(recs, store.DATA_DIR)
                st["saved_new"] = st.get("saved_new", 0) + (saved.get("new") or 0)
                st["saved_updated"] = st.get("saved_updated", 0) + \
                    (saved.get("updated") or 0)
                # ⚠️ (09-Dec) BUG FIX: cursor PEHLE persist karo, phir
                #    found file me likho. Pehle likhte the aur BAAD me
                #    cursor save hota tha - beech me app restart (Hostinger
                #    ~45 min) ho gaya to wahi chunk dobara chalta aur
                #    SAME IDs file me DUPLICATE ho jate (relay bandwidth
                #    waste + multi_found count galat).
                cur += len(chunk)
                st["cursor_multi"] = cur
                st["multi_done"] = cur
                st["multi_found"] = st.get("multi_found", 0) + len(recs)
                st["error"] = ""
                _write_state(st)
                # de-dup: pehle se likhe IDs dobara mat likho
                _new_ids = [x for x in sorted(recs.keys()) if x not in _seen]
                if _new_ids:
                    found_file.write("\n".join(_new_ids))
                    found_file.write("\n")
                    found_file.flush()
                    for _x in _new_ids:
                        _seen.add(_x)
            else:
                # Relay / TMS available nahi hai - ruk jao. Warna 1 lakh IDs
                # ke 100 chunks "not found" mark hote aur list khatam ho jaati.
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("the relay / TMS did not answer - the import is "
                               "paused (your ID list is safe). Press Resume "
                               "when the VPN is back.")
                st["updated"] = _stamp()
                _write_state(st)
                print("[IMPORT] paused at %d - relay/TMS unavailable"
                      % cur, flush=True)
                break
            if cur % RELOAD_EVERY == 0:
                try:
                    store.reload()
                except Exception:
                    pass
            if progress:
                progress(cur, len(ids), "bulk status (multi-track)")
            print("[IMPORT] multi %d/%d (found %d, errors %d)"
                  % (cur, len(ids), st.get("multi_found") or 0,
                     st.get("errors") or 0), flush=True)
    finally:
        try:
            found_file.close()
        except Exception:
            pass
    try:
        paths.trim_memory()
    except Exception:
        pass


def _phase_detail(st, progress):
    """Optional phase - per-ID customer detail (PII)."""
    found = _read_lines(FOUND_FILE)
    cur = int(st.get("cursor_detail") or 0)
    if cur >= len(found):
        return
    st["phase"] = "detail"
    _write_state(st)
    print("[IMPORT] detail phase start - %d IDs (%d workers)"
          % (len(found), DETAIL_WORKERS), flush=True)

    from concurrent.futures import ThreadPoolExecutor, as_completed
    batch = []
    since_ckpt = 0
    since_reload = 0
    errors = 0
    done = cur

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

    ids = found[cur:]
    # ⚠️ (09-Dec) BUG FIX: pehle `cursor_detail` ek INDEX hai aur `done`
    #    har ATTEMPTED ID ka count hai (failures bhi). Isliye relay/TMS
    #    down hone par un customers ke contact PERMANENTLY chhoot jate
    #    the - resume un IDs ke PEECHE se shuru hota tha, aur job "done"
    #    ho jata tha. Ab failed IDs alag list me re-queue hoti hain aur
    #    resume pe dobara try hoti hain.
    _failed = list(st.get("detail_failed") or [])
    if _failed:
        ids = ids + [x for x in _failed if x not in set(ids)]
    _failed = []
    last_fail = 0
    ex = ThreadPoolExecutor(max_workers=DETAIL_WORKERS)
    try:
        futs = {ex.submit(_detail_one, sid): sid for sid in ids}
        for f in as_completed(futs):
            sid = futs[f]
            try:
                _, dt, _sec = f.result()
            except Exception as e:
                dt = {"_error": "%s" % e}
            err = str(dt.get("_error") or "")
            if dt and not err:
                batch.append({sid: dt})
                st["detail_done"] = st.get("detail_done", 0) + 1
                last_fail = 0
            elif err:
                errors += 1
                last_fail += 1
                # ⚠️ failed ID re-queue (resume pe retry hoga)
                if sid not in _failed:
                    _failed.append(sid)
            done += 1
            since_ckpt += 1
            since_reload += 1
            if since_ckpt >= CKPT_EVERY:
                since_ckpt = 0
                st["cursor_detail"] = done
                st["detail_failed"] = list(_failed)
                st["errors"] = st.get("errors", 0) + errors
                errors = 0
                _write_state(st)
            flush()
            if progress:
                progress(done, len(ids), "customer detail")
            # sab fail ho raha hai (relay/TMS down) - ruk jao
            if last_fail >= 30:
                break
            # ── VPN laptop worker offline ho gaya? ───────────────────────
            # 30 consecutive fail = worker band hai. Ruk jao, warna har
            # ID 2 minute wait karke fail hoga.
            if done % 25 == 0 and last_fail >= 10:
                w = tms.worker_online()
                if not w.get("ok"):
                    st["status"] = "paused"
                    st["phase"] = "paused"
                    st["error"] = (
                        "the VPN laptop worker is not available (%s) - the "
                        "import is paused and your ID list is safe."
                        % (w.get("reason") or "offline"))
                    _write_state(st)
                    print("[IMPORT] detail paused - %s" % st["error"],
                          flush=True)
                    break
    finally:
        ex.shutdown(wait=True)
    flush(force=True)
    st["cursor_detail"] = done
    st["detail_failed"] = list(_failed)
    st["errors"] = st.get("errors", 0) + errors
    _write_state(st)


# ── boot resume ──────────────────────────────────────────────────────────
def resume_if_needed():
    """App boot par chal raha import resume karo (app restart = normal)."""
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "import": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    # ⚠️ (07-Dec) SEPARATE FILE flag bhi check karo - state JSON ka stale
    #    in-memory dict `admin_stopped` ko wipe kar deta tha.
    try:
        from core import flags
        if flags.is_set(FLAG):
            return {"ok": True, "skipped": True, "reason": "cancelled"}
    except Exception:
        pass
    if st.get("status") == "paused":
        if st.get("admin_stopped") or st.get("error") == "cancelled by admin":
            return {"ok": True, "skipped": True, "reason": "cancelled"}
        # relay down hai to mat chalao (wapas try karenge)
        try:
            r = tms.relay("ping", timeout=25)
            if not (r or {}).get("ok"):
                print("[IMPORT] relay down - resume nahi kiya", flush=True)
                return {"ok": True, "skipped": True, "relay": "down"}
        except Exception:
            return {"ok": True, "skipped": True, "relay": "down"}
    return resume()
