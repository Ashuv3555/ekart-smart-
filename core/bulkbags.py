"""SUPER BULK BAG IDs - 10,000 se 1,00,000 bag IDs background me check karna.

Smart Search ka bulk bag tab chhoti list ke liye hai (3,000 bags tak).
Ye module badi list ke liye hai:

  * user bag IDs paste karta hai (ya .txt / .csv upload karta hai)
  * list PRIVATE folder me ek file me save hoti hai
  * background job TMS se bag multi-track karta hai
    (chunk 200 - relay ka batch limit 15 ke andar; 6 chunk ek saath)
  * har round ke baad bags app data me MERGE hote hain
  * (optional) us bags ke SAARE shipments bhi laaye jaate hain
    - wahi "Bag -> Shipments" flow, par 1 lakh bags tak
  * progress PRIVATE state file me checkpoint hota hai - app har 45 min
    restart hota hai (host ka 60-min limit), isliye boot par job apne aap
    resume ho jaata hai

Files (PRIVATE - gitignored):
    private/bulk_bags_state.json    checkpoint + counters
    private/bulk_bags_ids.txt       original bag list (one per line)
    private/bulk_bags_found.txt     bag IDs jinke record mil gaye
"""
import json
import os
import threading
import time

try:
    from core import ingest, jobs, paths, store, tms
except ImportError:                     # direct module import
    from . import ingest, jobs, paths, store, tms  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_state.json")
IDS_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_ids.txt")
FOUND_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_found.txt")

# relay ka batch limit 15 hai - isliye ek call me 200 bag IDs
BAG_CHUNK = int(os.environ.get("EKART_BAGB_CHUNK", "200"))
# ek round me kitne chunks parallel (worker side bhi parallel hai)
ROUND_CHUNKS = int(os.environ.get("EKART_BAGB_ROUND_CHUNKS", "6"))
# shipments ke liye
SHIP_CHUNK = int(os.environ.get("EKART_BAGB_SHIP_CHUNK", "1000"))
DETAIL_WORKERS = int(os.environ.get("EKART_BAGB_WORKERS", "6"))
DETAIL_BATCH = int(os.environ.get("EKART_BAGB_DETAIL_BATCH", "100"))
DETAIL_TIMEOUT = int(os.environ.get("EKART_BAGB_DETAIL_TIMEOUT", "90"))
RELOAD_EVERY = int(os.environ.get("EKART_BAGB_RELOAD_EVERY", "10000"))

MAX_BAGS = int(os.environ.get("EKART_BAGB_MAX_BAGS", "100000"))

_lock = threading.Lock()
_run_lock = threading.Lock()
_cancel = threading.Event()


# ── file helpers ─────────────────────────────────────────────────────────
def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return default


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_state():
    return _read(STATE_FILE, {})


def _write_state(d):
    d["updated"] = _stamp()
    return _write_json(STATE_FILE, d)


def _write_lines(path, ids):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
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
def parse_bags(raw):
    """Raw text / list se clean bag-ID list (unique, order me)."""
    if isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        text = str(raw or "")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" not in text and "\t" in text:
            parts = text.split("\t")
        else:
            parts = text.split("\n")
    out = []
    seen = set()
    for p in parts:
        t = str(p or "").strip().split(",")[0].split("\t")[0].strip()
        t = t.strip("\"' ")
        if not t or t.lower() in ("bag_id", "bagid", "bag_tracking_id", "bag",
                                  "id", "tracking_id"):
            continue
        if len(t) < 5 or len(t) > 40:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= MAX_BAGS:
            break
    return out


# ── status ───────────────────────────────────────────────────────────────
def status():
    """Super bulk bag job ka current state."""
    st = _read_state()
    st["running"] = _run_lock.locked()
    st["cancelled"] = _cancel.is_set()
    st.setdefault("status", "idle")          # idle|running|paused|done|error
    st.setdefault("phase", "idle")           # multi|follow|detail|done
    st.setdefault("total", 0)
    st.setdefault("done", 0)
    st.setdefault("found", 0)
    st.setdefault("errors", 0)
    st.setdefault("ship_total", 0)
    st.setdefault("ship_done", 0)
    st.setdefault("cursor", 0)
    st.setdefault("with_shipments", True)
    st.setdefault("with_detail", False)
    st.setdefault("detail_done", 0)
    st.setdefault("detail_pending", 0)
    st["state_file"] = STATE_FILE
    st["max_bags"] = MAX_BAGS
    return st


# ── start / cancel / resume / clear ──────────────────────────────────────
def start(bag_ids=None, with_shipments=True, with_detail=False):
    """Super bulk bag search start (background job)."""
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    bags = parse_bags(bag_ids)
    if not bags:
        return {"ok": False, "error": "No bag IDs found in the list"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "bags": status()}
    _cancel.clear()
    _write_lines(IDS_FILE, bags)
    _write_lines(FOUND_FILE, [])
    st = {
        "status": "running", "phase": "multi",
        "started": _stamp(), "updated": _stamp(),
        "total": len(bags), "cursor": 0, "done": 0, "found": 0, "errors": 0,
        "with_shipments": bool(with_shipments),
        "with_detail": bool(with_detail),
        "ship_total": 0, "ship_done": 0,
        "detail_done": 0, "detail_pending": 0,
        "finished": "", "error": "",
    }
    _write_state(st)
    job_id = jobs.start(_run, kind="bulk-bags",
                        meta={"bags": len(bags),
                              "with_shipments": bool(with_shipments)})
    return {"ok": True, "job_id": job_id, "total": len(bags), "bags": status()}


def cancel():
    """Chalu job rok do (jo data save ho chuka hai wahi rahega)."""
    _cancel.set()
    st = _read_state()
    if st.get("status") == "running":
        st["status"] = "paused"
        st["error"] = "cancelled by admin"
        _write_state(st)
    return {"ok": True, "bags": status()}


def resume():
    """Paused job wapas chalao (list file se)."""
    st = _read_state()
    if not st:
        return {"ok": False, "error": "Nothing to resume"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "bags": status()}
    if not _read_lines(IDS_FILE):
        return {"ok": False, "error": "The bag ID list file is missing"}
    st = dict(st)
    st["status"] = "running"
    st["error"] = ""
    _write_state(st)
    _cancel.clear()
    job_id = jobs.start(_run, kind="bulk-bags",
                        meta={"bags": st.get("total") or 0, "resumed": True})
    return {"ok": True, "job_id": job_id, "bags": status()}


def clear():
    """History + list files hatao (shipment data nahi hatta)."""
    _cancel.set()
    for p in (STATE_FILE, IDS_FILE, FOUND_FILE):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    return {"ok": True}


# ── worker ───────────────────────────────────────────────────────────────
def _run(progress):
    with _run_lock:
        st = _read_state()
        if not st or st.get("status") in (None, "idle"):
            return {"skipped": "no bulk bag state"}
        try:
            bags = _read_lines(IDS_FILE)
            if not bags:
                st["status"] = "error"
                st["error"] = "the bag ID list file is missing"
                _write_state(st)
                return {"error": st["error"]}
            if st.get("total") != len(bags):
                st["total"] = len(bags)
            _phase_multi(st, bags, progress)
            if st.get("status") == "running" and st.get("with_shipments"):
                _phase_shipments(st, progress)
            if st.get("status") == "running" and st.get("with_detail"):
                _phase_detail(st, progress)
            if _cancel.is_set():
                st["status"] = "paused"
                st["error"] = "cancelled by admin"
            elif st.get("phase") == "done":
                st["status"] = "done"
                st["finished"] = _stamp()
            else:
                st["status"] = "paused"
                if not st.get("error"):
                    st["error"] = "the relay / TMS did not answer - paused"
            _write_state(st)
            try:
                store.reload()
            except Exception:
                pass
            return {"total": st.get("total"), "done": st.get("done"),
                    "found": st.get("found"), "errors": st.get("errors"),
                    "ship_total": st.get("ship_total"),
                    "ship_done": st.get("ship_done"),
                    "status": st.get("status")}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            _write_state(st)
            raise


def _phase_multi(st, bags, progress):
    """Bag IDs -> TMS bag records (round by round, checkpoint ke saath)."""
    cur = int(st.get("cursor") or 0)
    if cur >= len(bags):
        st["phase"] = "follow"
        _write_state(st)
        return
    st["phase"] = "multi"
    _write_state(st)
    found_file = open(FOUND_FILE, "a", encoding="utf-8")
    round_size = BAG_CHUNK * ROUND_CHUNKS
    try:
        while cur < len(bags):
            if _cancel.is_set():
                return
            w = tms.worker_online()
            if not w.get("ok"):
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = (
                    "the VPN laptop worker is not available (%s) - the bulk bag "
                    "search is paused and your bag list is safe. It continues "
                    "automatically when the worker is back."
                    % (w.get("reason") or "offline"))
                _write_state(st)
                print("[BULKBAGS] paused at %d - %s" % (cur, st["error"]),
                      flush=True)
                return
            chunk = bags[cur:cur + round_size]
            try:
                recs = tms.bag_multi_track(chunk, chunk=BAG_CHUNK, timeout=280)
            except Exception as e:
                st["errors"] = st.get("errors", 0) + len(chunk)
                st["error"] = "%s: %s" % (type(e).__name__, e)
                _write_state(st)
                print("[BULKBAGS] round failed at %d: %s" % (cur, e), flush=True)
                return
            if recs:
                try:
                    ingest.merge_bags(recs, store.DATA_DIR)
                except Exception:
                    pass
                found_file.write("\n".join(sorted(recs.keys())))
                found_file.write("\n")
                found_file.flush()
                st["found"] = (st.get("found") or 0) + len(recs)
            else:
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("the relay / TMS did not answer - the bulk bag "
                               "search is paused (your bag list is safe).")
                _write_state(st)
                print("[BULKBAGS] paused at %d - relay unavailable" % cur,
                      flush=True)
                return
            cur += len(chunk)
            st["cursor"] = cur
            st["done"] = cur
            st["error"] = ""
            _write_state(st)
            try:
                store.reload()
            except Exception:
                pass
            if progress:
                progress(cur, len(bags), "bag records")
            print("[BULKBAGS] bags %d/%d (found %d)"
                  % (cur, len(bags), st.get("found") or 0), flush=True)
    finally:
        try:
            found_file.close()
        except Exception:
            pass
    st["phase"] = "follow"
    _write_state(st)
    try:
        paths.trim_memory()
    except Exception:
        pass


def _shipment_ids_of(bag_ids):
    """In bags ke shipment IDs (unique, order me)."""
    bags_data, index = store.bag_dataset()
    want = set(str(b).upper() for b in (bag_ids or []))
    out = []
    seen = set()
    for b in bags_data:
        bid = str(b.get("bag_tracking_id") or b.get("bag_id") or "").upper()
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
    return out


def _phase_shipments(st, progress):
    """Us bags ke SAARE shipments -> All Shipments."""
    st["phase"] = "follow"
    _write_state(st)
    found_bags = _read_lines(FOUND_FILE)
    ids = _shipment_ids_of(found_bags)
    st["ship_total"] = len(ids)
    _write_state(st)
    if not ids:
        st["phase"] = "done"
        _write_state(st)
        return
    cur = int(st.get("ship_done") or 0)
    while cur < len(ids):
        if _cancel.is_set():
            return
        w = tms.worker_online()
        if not w.get("ok"):
            st["status"] = "paused"
            st["phase"] = "paused"
            st["error"] = ("the VPN laptop worker is not available (%s) - "
                           "paused." % (w.get("reason") or "offline"))
            _write_state(st)
            return
        chunk = ids[cur:cur + SHIP_CHUNK]
        try:
            recs = tms.multi_track(chunk, chunk=SHIP_CHUNK, timeout=280)
        except Exception as e:
            st["errors"] = st.get("errors", 0) + len(chunk)
            st["error"] = "%s: %s" % (type(e).__name__, e)
            _write_state(st)
            return
        if recs:
            try:
                ingest.merge_shipments(recs, store.DATA_DIR)
                st["found"] = (st.get("found") or 0) + len(recs)
            except Exception:
                pass
        else:
            st["status"] = "paused"
            st["phase"] = "paused"
            st["error"] = "the relay / TMS did not answer - paused"
            _write_state(st)
            return
        cur += len(chunk)
        st["ship_done"] = cur
        st["error"] = ""
        _write_state(st)
        try:
            store.reload()
        except Exception:
            pass
        if progress:
            progress(cur, len(ids), "shipments")
        print("[BULKBAGS] shipments %d/%d" % (cur, len(ids)), flush=True)
    st["phase"] = "done" if not st.get("with_detail") else "detail"
    _write_state(st)


def _phase_detail(st, progress):
    """Optional phase - customer contact (PII), bahut slow."""
    found_bags = _read_lines(FOUND_FILE)
    ids = _shipment_ids_of(found_bags)
    if not ids:
        st["phase"] = "done"
        _write_state(st)
        return
    st["phase"] = "detail"
    _write_state(st)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    batch = []
    done = int(st.get("detail_done") or 0)
    errors = int(st.get("errors") or 0)
    todo = ids[done:]
    st["detail_pending"] = len(todo)
    _write_state(st)

    def one(sid):
        try:
            dt = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False)
        except Exception as e:
            dt = {"_error": "%s: %s" % (type(e).__name__, e)}
        return sid, (dt or {})

    def flush(force=False):
        nonlocal batch
        if batch and (force or len(batch) >= DETAIL_BATCH):
            try:
                ingest.merge_details(dict(batch), compact=True)
            except Exception:
                pass
            batch = []

    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as ex:
        futs = {ex.submit(one, sid): sid for sid in todo}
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
            else:
                errors += 1
            done += 1
            flush()
            if done % 25 == 0:
                st["detail_done"] = done
                st["detail_pending"] = max(0, len(ids) - done)
                st["errors"] = errors
                _write_state(st)
            if progress:
                progress(done, len(ids), "customer contact")
    flush(force=True)
    st["detail_done"] = done
    st["detail_pending"] = 0
    st["errors"] = errors
    st["phase"] = "done"
    _write_state(st)


# ── boot resume ──────────────────────────────────────────────────────────
def resume_if_needed():
    """App boot par chal raha bulk bag job resume karo."""
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "bags": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    if st.get("status") == "paused":
        if st.get("error") == "cancelled by admin":
            return {"ok": True, "skipped": True, "reason": "cancelled"}
        try:
            r = tms.relay("ping", timeout=25)
            if not (r or {}).get("ok"):
                print("[BULKBAGS] relay down - resume nahi kiya", flush=True)
                return {"ok": True, "skipped": True, "relay": "down"}
        except Exception:
            return {"ok": True, "skipped": True, "relay": "down"}
    return resume()
