"""BULK CUSTOMER CONTACT - 100 / 500 shipments ka customer detail ek saath.

Pehle har shipment ke liye alag-alag kholna padta tha. Ab:
  * list view me "Fetch contact for selected" -> ek background job
  * "Contact missing" queue -> jin shipments ka customer contact abhi
    nahi mila (naam / address / pincode)

Customer contact PRIVATE file me rehta hai (`private/detail_pii.json`) -
public repo me kabhi commit nahi hota.

Checkpoint: `private/contact_bulk_state.json` (app 45 min me restart hota
hai, isliye kaam wahin se continue hota hai).
"""
import json
import os
import threading
import time

try:
    from core import contact, ingest, jobs, store, tms
except ImportError:                     # direct module import
    from . import contact, ingest, jobs, store, tms  # type: ignore

PRIVATE_DIR = os.environ.get("EKART_PRIVATE_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "private")
STATE_FILE = os.path.join(PRIVATE_DIR, "contact_bulk_state.json")

WORKERS = int(os.environ.get("EKART_CONTACT_WORKERS", "10"))
BATCH = int(os.environ.get("EKART_CONTACT_BATCH", "25"))
MAX_IDS = int(os.environ.get("EKART_CONTACT_MAX", "5000"))
# Per-ID detail call ~60-90 s lagti hai - isliye timeout 90 s aur poll sleep
# 1.5 s (relay se result thoda der aata hai).
DETAIL_TIMEOUT = int(os.environ.get("EKART_CONTACT_TIMEOUT", "90"))
POLL_SLEEP = float(os.environ.get("EKART_CONTACT_POLL_SLEEP", "1.5"))

_lock = threading.Lock()
_run_lock = threading.Lock()
_cancel = threading.Event()


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _state():
    d = _read(STATE_FILE, {})
    return d if isinstance(d, dict) else {}


def _save_state(d):
    d["updated"] = _stamp()
    return _write(STATE_FILE, d)


# ── MISSING QUEUE ────────────────────────────────────────────────────────
# 38,000+ shipments scan karne me kuch second lagte hain - isliye list
# 60 second ke liye cache rehti hai (har list view me turant dikhe).
_MISS_TTL = int(os.environ.get("EKART_CONTACT_CACHE", "60"))
_missing_cache = {"at": 0.0, "rows": []}


def _invalidate():
    _missing_cache["at"] = 0.0
    _missing_cache["rows"] = []


def _detail_map():
    store.load()
    return store.load().get("detail") or {}


def _missing_rows_all():
    """Har shipment ka contact-missing status (cached)."""
    now = time.time()
    if _missing_cache["rows"] and (now - _missing_cache["at"]) < _MISS_TTL:
        return _missing_cache["rows"]
    det = _detail_map()
    rows = []
    for s in store.all_shipments():
        sid = s.get("shipment_id")
        if not sid:
            continue
        if store.is_excluded(sid):
            continue
        d = det.get(sid) or {}
        if contact.has_contact(d):
            continue
        rows.append({"shipment_id": sid,
                     "item": s.get("item_names") or "",
                     "hub": s.get("delivery_hub") or "",
                     "pincode": s.get("delivery_pincode") or "",
                     "status": s.get("status") or "",
                     "status_group": s.get("status_group") or "",
                     "cod": s.get("total_price") or 0})
    _missing_cache["rows"] = rows
    _missing_cache["at"] = now
    return rows


def missing_ids(limit=0):
    """Jin shipments ka customer contact abhi nahi mila."""
    rows = _missing_rows_all()
    out = [r["shipment_id"] for r in rows]
    if limit:
        out = out[:limit]
    return out


def missing_count():
    return len(_missing_rows_all())


def missing_rows(limit=100, page=1, q=None):
    """'Contact missing' queue - list view ke liye."""
    rows = _missing_rows_all()
    ql = (q or "").strip().lower()
    if ql:
        rows = [r for r in rows
                if ql in ("%s %s %s" % (r["shipment_id"], r["item"],
                                        r["pincode"])).lower()]
    total = len(rows)
    per = max(1, min(int(limit or 100), 500))
    p = max(1, int(page or 1))
    start = (p - 1) * per
    return {"ok": True, "total": total, "page": p, "per_page": per,
            "pages": (total + per - 1) // per,
            "rows": rows[start:start + per]}


# ── START / STATUS ───────────────────────────────────────────────────────
def status():
    st = _state()
    st["pending_count"] = len(st.get("pending") or [])
    st.pop("pending", None)
    st["running"] = _run_lock.locked()
    st["cancelled"] = _cancel.is_set()
    st.setdefault("status", "idle")
    st.setdefault("phase", "idle")
    st.setdefault("total", 0)
    st.setdefault("done", 0)
    st.setdefault("found", 0)
    st.setdefault("errors", 0)
    st["state_file"] = STATE_FILE
    return st


def start(ids=None, with_missing=False):
    """Bulk contact fetch shuru karo (background job).

    ids         : list of tracking IDs (None = sab missing wale)
    with_missing: True = jitne contact missing hain unhe bhi add karo
    """
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    todo = []
    seen = set()
    for sid in (ids or []):
        sid = str(sid or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            todo.append(sid)
    if with_missing:
        for sid in missing_ids(limit=MAX_IDS):
            if sid not in seen:
                seen.add(sid)
                todo.append(sid)
    if not todo:
        return {"ok": True, "job_id": "", "follow": status(),
                "note": "Every shipment already has the customer contact"}
    if len(todo) > MAX_IDS:
        todo = todo[:MAX_IDS]
    if _run_lock.locked():
        st = _state()
        have = set(st.get("pending") or [])
        add = [i for i in todo if i not in have]
        if add:
            st["pending"] = list(st.get("pending") or []) + add
            st["total"] = len(st["pending"]) + (st.get("done") or 0)
            _save_state(st)
        return {"ok": True, "already": True, "follow": status()}
    st = {"status": "running", "phase": "detail", "started": _stamp(),
          "total": len(todo), "pending": list(todo), "done": 0, "found": 0,
          "errors": 0, "finished": "", "error": "",
          "all_missing": bool(with_missing)}
    _save_state(st)
    _cancel.clear()
    job_id = jobs.start(_run, kind="contact-bulk",
                        meta={"total": len(todo)})
    return {"ok": True, "job_id": job_id, "follow": status()}


def cancel():
    _cancel.set()
    st = _state()
    if st.get("status") == "running":
        st["status"] = "paused"
        st["error"] = "cancelled by admin"
        _save_state(st)
    return {"ok": True, "follow": status()}


def resume():
    st = _state()
    if not (st.get("pending") or []):
        return {"ok": False, "error": "Nothing to resume"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "follow": status()}
    _cancel.clear()
    st["status"] = "running"
    st["error"] = ""
    _save_state(st)
    job_id = jobs.start(_run, kind="contact-bulk", meta={"resume": True})
    return {"ok": True, "job_id": job_id, "follow": status()}


def resume_if_needed():
    """App boot par chal raha contact-fill job resume karo.

    App har 45 min restart hota hai - state file me "running" pada rahta to
    user ko har baar Resume dabana padta. Auto-resume se kaap chalta rehta hai.
    """
    st = _state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "follow": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    if st.get("error") == "cancelled by admin":
        return {"ok": True, "skipped": True, "reason": "cancelled"}
    if not (st.get("pending") or []):
        return {"ok": True, "skipped": True, "reason": "nothing pending"}
    return resume()


def _import_running():
    """Naya bulk import chal raha hai? (usko relay priority chahiye)"""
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


# ── WORKER ───────────────────────────────────────────────────────────────
def _fetch_one(sid):
    """Ek tracking ID ka customer detail (sirf 1 relay call).

    ⚠️ track_one() 2 call karta hai (multi-track + track) aur global circuit
    breaker bhi lagata hai - bulk me usse har 2 fail ke baad 5 min ke liye
    detail endpoint skip ho jata tha. Yahan direct _detail_raw use hota hai
    (circuit=False) - bilkul waisa hi jaisa bulk pull karta hai.
    """
    try:
        rec = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False,
                              poll_sleep=POLL_SLEEP) or {}
    except Exception as e:
        return sid, None, "%s: %s" % (type(e).__name__, e)
    if rec.get("_error"):
        return sid, None, (rec or {}).get("_error") or "not found"
    if not rec:
        return sid, None, "not found"
    try:
        ingest.merge_details({sid: rec})
    except Exception:
        pass
    _invalidate()
    d = (store.detail(sid) or {})
    return sid, (contact.contact_of(d) or None), ""


def _run(progress):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with _run_lock:
        st = _state()
        try:
            done = 0
            found = 0
            errors = 0
            done_all = set()
            # "Fetch all" ek hi run me poori missing queue khatam karta hai -
            # batch khatam hone par agle 5,000 missing IDs apne aap pick ho
            # jate hain (user ko baar baar click nahi karna padta).
            while True:
                # Bulk import (50k+ IDs) chal raha hai to usko relay do -
                # contact fill baad me, warna dono ek saath slow ho jate hain.
                if _import_running():
                    st["status"] = "paused"
                    st["phase"] = "paused"
                    st["error"] = ("a bulk import is running - the customer "
                                   "contact fill will continue after it")
                    _save_state(st)
                    print("[CONTACT] paused - a bulk import is running",
                          flush=True)
                    break
                pending = list(st.get("pending") or [])
                if not pending:
                    if st.get("all_missing") and not _cancel.is_set():
                        nxt = [s for s in missing_ids(limit=MAX_IDS)
                               if s not in done_all]
                        if nxt:
                            pending = nxt
                            st["pending"] = pending
                            st["total"] = (st.get("total") or 0) + len(nxt)
                            _save_state(st)
                            print("[CONTACT] next batch: %d ID(s)"
                                  % len(nxt), flush=True)
                        else:
                            break
                    else:
                        break
                with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                    futs = {ex.submit(_fetch_one, sid): sid for sid in pending}
                    for f in as_completed(futs):
                        if _cancel.is_set():
                            break
                        sid = futs[f]
                        try:
                            _, det, err = f.result()
                        except Exception:
                            det, err = None, "failed"
                        done_all.add(sid)
                        if det:
                            found += 1
                        else:
                            errors += 1
                        done += 1
                        st["pending"] = [x for x in pending if x not in done_all]
                        st["done"] = done
                        st["found"] = found
                        st["errors"] = errors
                        _save_state(st)
                        if progress:
                            progress(done, len(pending), "customer contact")
            try:
                store.reload()
            except Exception:
                pass
            _invalidate()
            if st.get("pending"):
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("the relay / TMS did not answer - %d shipment(s) "
                               "are still pending" % len(st["pending"]))
            else:
                st["status"] = "done"
                st["phase"] = "done"
                st["finished"] = _stamp()
                st["error"] = ""
            _save_state(st)
            return {"total": st.get("total"), "done": done, "found": found,
                    "errors": errors}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            _save_state(st)
            raise
