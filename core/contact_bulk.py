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
    from core import contact, ingest, jobs, sq, store, tms
    from core import isttime
except ImportError:                     # direct module import
    from . import contact, ingest, jobs, sq, store, tms  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = os.environ.get("EKART_PRIVATE_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "private")
STATE_FILE = os.path.join(PRIVATE_DIR, "contact_bulk_state.json")

WORKERS = int(os.environ.get("EKART_CONTACT_WORKERS", "6"))
BATCH = int(os.environ.get("EKART_CONTACT_BATCH", "20"))
MAX_IDS = int(os.environ.get("EKART_CONTACT_MAX", "5000"))
# ⚠️ 06-Dec speed fix: ek relay wave me kitni detail calls push kare.
#    (worker 24 threads me parallel execute karta hai)
WAVE = int(os.environ.get("EKART_CONTACT_WAVE", "20"))
# Per-ID detail call ~60-90 s lagti hai - isliye timeout 120 s aur poll sleep
# 1.5 s (relay se result thoda der aata hai).
DETAIL_TIMEOUT = int(os.environ.get("EKART_CONTACT_TIMEOUT", "120"))
POLL_SLEEP = float(os.environ.get("EKART_CONTACT_POLL_SLEEP", "0.5"))
# Kitni baar retry kare (transient error - timeout / relay down)
MAX_ATTEMPTS = int(os.environ.get("EKART_CONTACT_ATTEMPTS", "3"))
# Har N batch ke baad VPN laptop worker online hai ya nahi - check karo
WORKER_CHECK_EVERY = int(os.environ.get("EKART_CONTACT_CHECK_EVERY", "4"))
# Relay priority lane ka naam (admin Stop ke baad release karte hain)
LANE = "contact-bulk"
# ⚠️ (07-Dec) DURABLE admin-stop flag (separate file - state JSON se safe)
FLAG = "contact-bulk.stopped"

_lock = threading.Lock()
_run_lock = threading.Lock()
_cancel = threading.Event()


def _stamp():
    return isttime.stamp()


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
# ⚠️ (09-Dec) BUG FIX: pehle ek shared "at" timestamp tha - "rows" aur
#    "rows_hidden" dono variants ke liye. Ek variant recompute karte hi
#    doosra bhi STALE ho jata tha (ya ulta - purana data fresh samajh
#    aata). Ab PER-KEY timestamp hai.
_missing_cache = {"rows": {"at": 0.0, "rows": []},
                  "rows_hidden": {"at": 0.0, "rows": []}}


def _invalidate():
    # ⚠️ (09-Dec) pehle sirf "rows" clear hota tha - "rows_hidden"
    #    wala cache STALE rehta tha (admin exclusion rule change karke
    #    hidden view dekhta to purana data dikhta).
    for _k in ("rows", "rows_hidden"):
        _missing_cache[_k]["at"] = 0.0
        _missing_cache[_k]["rows"] = []


def _cache_details(flat):
    """Naye customer details turant dikhne layak banao.

    PII PRIVATE SQLite DB me likha ja chuka hai (ingest.merge_details), to
    store.detail(sid) turant naya data de deta hai. Ye function sirf
    in-memory cache (agar koi ho) update karta hai.
    """
    if not flat:
        return
    try:
        state = store.load()
        dmap = state.get("detail")
        if isinstance(dmap, dict):
            for sid, rec in flat.items():
                cur = dict(dmap.get(sid) or {})
                for k, v in (rec or {}).items():
                    if v not in (None, "", [], {}):
                        cur[k] = v
                cur.setdefault("shipment_id", sid)
                dmap[sid] = cur
    except Exception:
        pass


def _detail_map():
    store.load()
    return store.load().get("detail") or {}


def _visible_shipments(show_hidden=False):
    """Sirf wahi shipments jo user ko DIKH rahe hain (exclusion filters).

    ⚠️ 06-Dec user feedback: "customer details kisne bola? abhi itna data
       filter bhi hua nahi hai - ye data tab chahiye jab sab filter ho."
       Pehle `store.all_shipments()` se SAARE (78k+) shipments scan hote
       the -> contact fill 8000+ invisible shipments ke liye TMS calls
       jala raha tha (pure waste).
       Ab: sirf visible (exclusion ke baad bacha hua) shipments.
    """
    try:
        r = store.query(per_page=0, show_hidden=bool(show_hidden))
        return r.get("rows") or []
    except Exception:
        try:
            return store.all_shipments()
        except Exception:
            return []


def _missing_rows_all(show_hidden=False):
    """Har VISIBLE shipment ka contact-missing status (cached)."""
    now = time.time()
    key = "rows_hidden" if show_hidden else "rows"
    ent = _missing_cache.setdefault(key, {"at": 0.0, "rows": []})
    if ent.get("rows") and (now - ent.get("at", 0.0)) < _MISS_TTL:
        return ent["rows"]
    # jin IDs ka customer contact mil chuka hai - ek set (fast)
    try:
        have = sq.detail_ids_with_contact()
    except Exception:
        have = set()
    rows = []
    # ⚠️ (09-Dec) PERF: pehle `store.query(per_page=0)` se POORI
    #    visible table ek list me materialize hoti thi (38k+ rows ->
    #    RAM spike) aur phir ek nayi list ban jati thi. Ab PAGE me
    #    page iterate karte hain - ek page ka data hi RAM me rehta hai.
    _page = 1000
    _pg = 1
    while True:
        try:
            r = store.query(per_page=_page, page=_pg,
                            show_hidden=bool(show_hidden))
        except Exception:
            break
        _rs = r.get("rows") or []
        for s in _rs:
            sid = s.get("shipment_id")
            if not sid:
                continue
            if sid in have:
                continue
            rows.append({"shipment_id": sid,
                         "item": s.get("item_names") or "",
                         "hub": s.get("delivery_hub") or "",
                         "pincode": s.get("delivery_pincode") or "",
                         "status": s.get("status") or "",
                         "status_group": s.get("status_group") or "",
                         "cod": s.get("total_price") or 0})
        _pages = int(r.get("pages") or 1)
        if _pg >= _pages or not _rs:
            break
        _pg += 1
    ent["rows"] = rows
    ent["at"] = now
    return rows


def missing_ids(limit=0, show_hidden=False):
    """Jin VISIBLE shipments ka customer contact abhi nahi mila."""
    rows = _missing_rows_all(show_hidden=show_hidden)
    out = [r["shipment_id"] for r in rows]
    if limit:
        out = out[:limit]
    return out


def missing_count(show_hidden=False):
    return len(_missing_rows_all(show_hidden=show_hidden))


def missing_rows(limit=100, page=1, q=None, show_hidden=False):
    """'Contact missing' queue - list view ke liye (visible rows only)."""
    rows = _missing_rows_all(show_hidden=show_hidden)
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
          "all_missing": bool(with_missing), "admin_stopped": False}
    _save_state(st)
    _cancel.clear()
    job_id = jobs.start(_run, kind="contact-bulk",
                        meta={"total": len(todo)})
    return {"ok": True, "job_id": job_id, "follow": status()}


def cancel():
    """Job rok do - durable `admin_stopped` flag (auto-resume na chalaye)."""
    _cancel.set()
    st = _state()
    st["admin_stopped"] = True
    if st.get("status") == "running":
        st["status"] = "paused"
        st["error"] = "cancelled by admin"
    _save_state(st)
    # ⚠️ (07-Dec BUG FIX) durable flag SEPARATE FILE me - state JSON ka
    #    stale in-memory dict ise wipe kar deta tha -> auto-resume queue
    #    ko wapas chala deta tha.
    try:
        from core import flags
        flags.set_flag(FLAG, True,
                       note="admin stopped the contact-bulk queue")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    return {"ok": True, "follow": status()}


def resume():
    """Admin ne khud Resume dabaya - chalao.

    ⚠️ 06-Dec: pending list ko VISIBLE missing set se REBUILD karte
       hain. Purani list me 8000+ invisible shipments the (unka contact
       nahi chahiye). Ab sirf wahi IDs bachte hain jo ab bhi visible
       hain aur contact missing hai.
    """
    st = _state()
    old_pending = list(st.get("pending") or [])
    try:
        vis = set(missing_ids(limit=0))
    except Exception:
        vis = set(old_pending)
    if vis:
        old_pending = [i for i in old_pending if i in vis]
        keep = set(old_pending)
        for i in list(vis)[:MAX_IDS]:
            if i not in keep:
                old_pending.append(i)
                keep.add(i)
        st["pending"] = old_pending
        st["total"] = len(old_pending) + len(st.get("done_all") or [])
        _save_state(st)
    if not (st.get("pending") or []):
        return {"ok": False, "error": "Nothing to resume"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "follow": status()}
    _cancel.clear()
    st["status"] = "running"
    st["error"] = ""
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _save_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)          # durable flag hatao
    except Exception:
        pass
    job_id = jobs.start(_run, kind="contact-bulk", meta={"resume": True})
    return {"ok": True, "job_id": job_id, "follow": status()}


def resume_if_needed():
    """App boot par chal raha contact-fill job resume karo.

    ⚠️ 06-Dec user feedback: contact details apne aap nahi chahiye -
       "ye data tab chahiye jab sab filter ho". Ab contact fill:
         * sirf VISIBLE (filter ke baad bache) shipments ke liye,
         * sirf admin ke explicit click par (auto-resume OFF).
       `EKART_CONTACT_AUTORESUME=1` se purana behaviour wapas la sakte
       hain (jo kabhi zaroori lage).
    """
    if os.environ.get("EKART_CONTACT_AUTORESUME", "0").lower() not in (
            "1", "true", "yes"):
        st = _state()
        return {"ok": True, "skipped": True, "reason": "manual-only",
                "follow": status()}
    st = _state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "follow": status()}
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
    if st.get("admin_stopped") or st.get("error") == "cancelled by admin":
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

    Returns (sid, raw_detail, error).
    """
    try:
        rec = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False,
                              poll_sleep=POLL_SLEEP,
                              stop_check=_cancel.is_set,
                              owner="contact-bulk") or {}
    except Exception as e:
        return sid, {}, "%s: %s" % (type(e).__name__, e)
    if rec.get("_error"):
        return sid, {}, (rec or {}).get("_error") or "not found"
    if not rec:
        return sid, {}, "not found"
    return sid, rec, ""


def _is_transient(err):
    """Ye error dobara try karne se theek ho sakta hai?"""
    e = str(err or "").lower()
    if "not found" in e or "http 404" in e:
        return False
    return True


def _run(progress):
    try:
        from tools.build_data import build_detail
    except ImportError:                     # direct module import
        from build_data import build_detail   # type: ignore
    with _run_lock:
        st = _state()
        try:
            found = int(st.get("found") or 0)
            errors = int(st.get("errors") or 0)
            no_contact = int(st.get("no_contact") or 0)
            done_all = set(st.get("done_all") or [])
            # ⚠️ `done` UNIQUE processed IDs ka count hona chahiye.
            #    Retry wale IDs dobara process hote hain - pehle
            #    `done += len(chunk)` unhe 2 baar gin leta tha
            #    (progress 100% se upar chala jata tha: done 9937
            #    vs total 8176).
            done = len(done_all)
            attempts = dict(st.get("attempts") or {})
            batches = int(st.get("batches") or 0)
            pause_reason = ""
            # "Fetch all" ek hi run me poori missing queue khatam karta hai -
            # batch khatam hone par agle 5,000 missing IDs apne aap pick ho
            # jate hain (user ko baar baar click nahi karna padta).
            while True:
                if _cancel.is_set():
                    pause_reason = "cancelled by admin"
                    break
                # Bulk import (50k+ IDs) chal raha hai to usko relay do -
                # contact fill baad me, warna dono ek saath slow ho jate hain.
                if _import_running():
                    pause_reason = ("a bulk import is running - the customer "
                                    "contact fill will continue after it")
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
                # ── VPN laptop worker online hai? ───────────────────────
                # Laptop offline ho to relay pe request pile up hoti hai
                # (har ID 4 minute wait karke fail) - isliye ruk jaate
                # hain aur user ko message dikhate hain.
                if batches % WORKER_CHECK_EVERY == 0:
                    w = tms.worker_online()
                    if not w.get("ok"):
                        pause_reason = (
                            "the VPN laptop worker is not available (%s) - "
                            "the customer contact fill will continue "
                            "automatically when it is back"
                            % (w.get("reason") or "offline"))
                        break
                chunk = pending[:BATCH]
                ok_recs = {}
                failed = []
                # ⚠️ 06-Dec speed fix: pehle har ID ka alag thread + alag
                #    relay push + alag polling loop tha (6 threads, relay
                #    pe SQLite lock storm). Ab ek wave me `WAVE` IDs push
                #    hoti hain (1 HTTP call) + result bhi 1 fetch call me.
                _wave = max(1, min(int(WAVE or 24), 60))
                for w0 in range(0, len(chunk), _wave):
                    if _cancel.is_set():
                        break
                    grp = chunk[w0:w0 + _wave]
                    try:
                        res = tms.detail_many(grp, timeout=DETAIL_TIMEOUT,
                                               owner=LANE,
                                               stop_check=_cancel.is_set,
                                               poll_sleep=POLL_SLEEP,
                                               wave=_wave)
                    except Exception as e:
                        res = [(sid, {}, "%s: %s" % (type(e).__name__, e))
                               for sid in grp]
                    for sid, rec, _secs in res:
                        # ⚠️ detail_many returns (sid, detail, seconds) -
                        #    error detail ke andar "_error" me hota hai.
                        rec = rec or {}
                        err = str(rec.get("_error") or "")
                        if err:
                            failed.append((sid, err))
                            st["last_error"] = str(err)[:200]
                        elif not rec:
                            failed.append((sid, "not found"))
                        else:
                            ok_recs[sid] = rec
                batches += 1
                # ── poora chunk ek hi write me merge karo ───────────────
                if ok_recs:
                    try:
                        ingest.merge_details(ok_recs)
                    except Exception as e:
                        print("[CONTACT] merge failed: %s: %s"
                              % (type(e).__name__, e), flush=True)
                # customer contact check (record ke andar hai - PII file
                # ka in-memory copy stale ho sakti hai, isliye record se
                # hi dekhte hain)
                flat = build_detail({"results": ok_recs})
                _cache_details(flat)
                for sid in ok_recs:
                    fr = flat.get(sid) or {}
                    if contact.has_contact(fr):
                        found += 1
                    else:
                        no_contact += 1
                errors += len(failed)
                # fail hue IDs ek dobara try honge (transient error)
                retry = []
                for sid, err in failed:
                    n = int(attempts.get(sid) or 0) + 1
                    attempts[sid] = n
                    if n < MAX_ATTEMPTS and _is_transient(err):
                        retry.append(sid)
                processed = set(ok_recs) | set(s for s, _ in failed)
                done_all |= processed
                # ⚠️ `done` = UNIQUE processed IDs (retry wale bhi ek hi
                #    baar count honge) - `done_all` update ke BAAD hi.
                done = len(done_all)
                st["pending"] = [x for x in pending if x not in processed] + retry
                st["done"] = done
                st["found"] = found
                st["errors"] = errors
                st["no_contact"] = no_contact
                st["attempts"] = attempts
                st["done_all"] = sorted(done_all)
                st["batches"] = batches
                _save_state(st)
                if progress:
                    progress(done, len(st["pending"]), "customer contact")
            try:
                store.reload()
            except Exception:
                pass
            _invalidate()
            if st.get("pending"):
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = pause_reason or (
                    "the relay / TMS did not answer - %d shipment(s) are still "
                    "pending" % len(st["pending"]))
                if pause_reason == "cancelled by admin":
                    # ⚠️ (07-Dec) admin ne stop kiya - durable flag bhi
                    #    state me rakho (stale writer ise wipe kar sakta hai,
                    #    isliye alag file wala flag primary hai).
                    st["admin_stopped"] = True
            else:
                st["status"] = "done"
                st["phase"] = "done"
                st["finished"] = _stamp()
                st["error"] = ""
            _save_state(st)
            return {"total": st.get("total"), "done": done, "found": found,
                    "errors": errors, "no_contact": no_contact}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            _save_state(st)
            raise
        finally:
            # ⚠️ (09-Dec) Relay lane LEAK: job khatam hone par lane
            #    release nahi hota tha -> priority file 20 min (TTL) tak
            #    "contact-bulk" ko hold karti rahi. Har web search 8 s extra
            #    wait karta tha (budget khatam -> TIMEOUT error).
            try:
                tms.release_priority(LANE)
            except Exception:
                pass
