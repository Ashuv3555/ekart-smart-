"""ALL_BAG_IDS - web ke saare bag IDs Google Sheet tab me push karta hai.

⚠️ (08-Dec) MANUAL push only - koi auto-run nahi. User button dabaye
   TABHI tab me likha jata hai.

Sheet : "Master Data - 3rd Party"  (leads.DEFAULT_SHEET_ID)
Tab   : ALL_BAG_IDS
Col A : BAG_ID (header) + ek bag ID per row

Bag IDs kaha se aate hain:
  * data/bags.json  -> bag_tracking_id  (bulk bag search ke records)
  * shipments table -> bag_id column    (jo bag ID parcel ke saath aaya)

Sheets API kabhi kabhi 503 / ReadTimeout deta hai - isliye:
  * long timeout (EKART_SHEET_TIMEOUT, default 90s)
  * har write step par retry (3 baar, back-off ke saath)
  * poora push BACKGROUND thread me chalta hai (HTTP request timeout
    nahi hona chahiye) - status `status()` se dekha jata hai
"""
import json
import os
import threading
import time

try:
    from core import paths, sq, store
    from core import isttime
except ImportError:                     # direct module import
    from . import paths, sq, store  # type: ignore
    from . import isttime  # type: ignore

TAB = "ALL_BAG_IDS"
HEADER = "BAG_ID"
PRIVATE_DIR = paths.PRIVATE_DIR
STATUS_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_push.json")
# ── AUTO-PUSH ledger (08-Dec) ────────────────────────────────────────────
# Sheet READ abhi down hai (values.get ReadTimeout) - is liye hum khud
# track karte hain: (a) kaunse IDs bhej chuke hain, (b) next free row.
SENT_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_sent.txt")
ROW_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_row.json")
PENDING_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_pending.txt")
AUTO_ON = str(os.environ.get("EKART_ALL_BAG_IDS_AUTO", "1")).lower() \
    not in ("0", "false", "no")
AUTO_GAP = float(os.environ.get("EKART_ALL_BAG_IDS_GAP", "1.6") or 1.6)
AUTO_BATCH = int(os.environ.get("EKART_ALL_BAG_IDS_BATCH", "1000") or 1000)
# ── SWEEP (safety net) ────────────────────────────────────────────────────
# ⚠️ (08-Dec) user: "koi bhi new bag id agar add hoti hai toh google mai
#    automatic add ho jaani chaiye". Ingest hooks (merge_bags /
#    merge_shipments) se aam data push ho jata hai - lekin koi bhi
#    NAYA path (manual import, restore, future code) ek ID chhud sakta
#    hai. Is liye ek SWEEP thread hai jo:
#      * bags.json ke saare bag IDs RAM se compare karta hai
#      * shipments table ke sirf NAYE rows (rowid watermark) dekhta hai
#      * jo ID ledger me nahi hai -> note_new() -> sheet me push
SWEEP_GAP = float(os.environ.get("EKART_ALL_BAG_IDS_SWEEP", "120") or 120)

# ⚠️ RLock (08-Dec): _lock ke andar _row_info() / sent_ids() call hote
#    hain jo bhi _lock lete hain -> normal Lock = DEADLOCK (app hang).
_lock = threading.RLock()
# ⚠️ Sheet write lock - manual push aur auto-push ek saath na chale
#    (warna rows mix ho jaati hain).
_sheet_lock = threading.RLock()
_job = {"state": "idle", "started": "", "finished": "", "ids": 0,
        "written": 0, "error": "", "running": False, "at": "",
        "last_range": ""}
_LAST = {"range": ""}
# auto-push ke liye
_auto_pending = set()
_auto_sent = set()
_auto_wake = threading.Event()
_auto_thread = None
# startup sweep ka thread reference (test me join karne ke liye - taaki
# offline test deterministic rahe aur background sweep beech me na aaye)
_sweep_thread = None
_auto_state = {"last_push": "", "auto_total": 0, "auto_pending": 0,
               "auto_errors": 0, "next_row": 0}
# sweep state (safety net)
_sweep_state = {"ship_rowid": 0, "ship_init": False, "at": 0.0, "sig": None,
                 "found": 0, "swept_at": "", "swept_total": 0, "runs": 0}
# ⚠️ (09-Dec) GAP FIX: sweep shipments table me sirf `rowid > watermark`
#    rows dekhta tha. UPDATE hui row (same rowid) kabhi scan hi nahi
#    hoti - to uska bag ID (jo baad me bhara) miss ho jata tha.
#    Har FULL_SCAN_EVERY sweep par poora DISTINCT bag_id scan (chhota
#    cost - index/seq scan ~50 ms) - updated rows bhi pakad me aate hain.
FULL_SCAN_EVERY = int(os.environ.get("EKART_ALL_BAG_IDS_FULLSCAN", "10") or 10)


def _stamp():
    return isttime.stamp()


# ── LEDGER (jo IDs sheet me hain) ───────────────────────────────────────
def _read_lines(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for x in f:
                b = x.strip().upper()
                if b:
                    out.append(b)
    except Exception:
        pass
    return out


def _write_lines(path, items):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(items))
            if items:
                f.write("\n")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _append_lines(path, items):
    """File me end me add karo (atomic-ish)."""
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(items))
            f.write("\n")
        return True
    except Exception:
        return False


_row_cache = {"d": None, "at": 0.0}


def _row_info():
    now = time.time()
    with _lock:
        c = _row_cache.get("d")
        if c is not None and (now - _row_cache.get("at", 0)) < 5:
            return dict(c)
    try:
        with open(ROW_FILE, encoding="utf-8") as f:
            d = json.load(f)
        d = d if isinstance(d, dict) else {}
    except Exception:
        d = {}
    with _lock:
        _row_cache["d"] = d
        _row_cache["at"] = now
    return dict(d)


def _save_row_info(next_row=None, max_row=None, header=None):
    d = _row_info()
    if next_row is not None:
        d["next_row"] = int(next_row)
    if max_row is not None:
        d["max_row"] = int(max_row)
    if header is not None:
        d["header"] = int(header)
    d["updated"] = _stamp()
    with _lock:
        _row_cache["d"] = d
        _row_cache["at"] = time.time()
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = ROW_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ROW_FILE)
        return True
    except Exception:
        return False


_sent_cache = {"set": None, "at": 0.0}


def sent_ids(max_age=30.0):
    """Jo bag IDs already sheet me push ho chuke hain.

    ⚠️ Cached (30 s) - file 65k+ lines ka hai aur har ingest call me
       padhna slow hota hai.
    """
    now = time.time()
    with _lock:
        c = _sent_cache.get("set")
        if c is not None and (now - _sent_cache.get("at", 0)) < max_age:
            return c
    s = set(_read_lines(SENT_FILE))
    with _lock:
        _sent_cache["set"] = s
        _sent_cache["at"] = now
    return s


def _sent_invalidate():
    with _lock:
        _sent_cache["set"] = None
        _sent_cache["at"] = 0.0


def pending_ids():
    """Ye IDs sheet me bhejne bache hain (restart-safe)."""
    return _read_lines(PENDING_FILE)


def note_new(bag_ids):
    """Nayi bag IDs note karo - background thread sheet me bhejegi.

    ⚠️ Ye koi blocking call NAHI hai (ingest fast rahega). IDs ek file
       me pending ke roop me save hote hain - app restart ho jaye tab
       bhi pending queue survive karti hai.
    """
    ids = []
    for b in (bag_ids or []):
        x = str(b or "").strip().upper()
        if x:
            ids.append(x)
    if not ids:
        return 0
    # jo pehle bhej chuke hain ya queue me hain - dobara mat bhejo
    try:
        sent = sent_ids()
    except Exception:
        sent = set()
    with _lock:
        already = set(_auto_pending)
    fresh = sorted({x for x in ids if x not in sent and x not in already})
    if not fresh:
        return 0
    with _lock:
        _auto_pending.update(fresh)
    _append_lines(PENDING_FILE, fresh)
    _sent_invalidate()
    try:
        from core import actlog
        actlog.note_event("sheet",
                           "auto-push queue: %d new bag ID(s)" % len(fresh),
                           new=len(fresh))
    except Exception:
        pass
    _auto_wake.set()
    return len(fresh)


def _seed_row_info():
    """next_row ko SEED karo (agar pata nahi hai).

    ⚠️ (08-Dec) BUG FIX: pehle auto-push ne row A2 se likh diya tha -
       manual push ke 65,319 IDs ko overwrite kar diya! Ab:
       * manual push status file me "written" rows likha hota hai
         (written = header + IDs) -> next_row = written + 1
       * agar status file nahi hai, to sent ledger se estimate karo
         (next_row = len(sent) + 2)
    """
    info = _row_info()
    start = int(info.get("next_row") or 0)
    if start >= 2:
        return info
    st = _read_status()
    written = int(st.get("written") or 0)
    if written >= 1:
        info["next_row"] = written + 1
        info["max_row"] = max(int(info.get("max_row") or 0), written)
        info["header"] = 1
        _save_row_info(next_row=info["next_row"], max_row=info["max_row"],
                       header=1)
        print("[ALL_BAG_IDS] next_row seeded from push status: %d"
              % info["next_row"], flush=True)
        return info
    try:
        sent = sent_ids()
    except Exception:
        sent = set()
    if sent:
        info["next_row"] = len(sent) + 2
        info["max_row"] = len(sent) + 1
        info["header"] = 1
        _save_row_info(next_row=info["next_row"], max_row=info["max_row"],
                       header=1)
        print("[ALL_BAG_IDS] next_row seeded from ledger: %d"
              % info["next_row"], flush=True)
    return info


def _auto_append(ids):
    """IDs ko sheet tab ke END me append karo (A{next_row}).

    ⚠️ Sheets READ (values.get) down hai - is liye hum khud "next free
       row" track karte hain (ROW_FILE). Manual push ke baad next_row
       reset hota hai.

    ⚠️ (09-Dec) BUG FIX - RACE: pehle `start` row lock ke BAHAR calculate
       hota tha. Agar usi waqt manual push chalu ho jata (jo sheet ko
       A1 se rewrite karta hai), to auto-push GALAT row par likh deta -
       sheet me rows ka gap banta ya purane IDs overwrite ho jate the.
       Ab: row calculate + write + pointer update - TEENO ek hi
       `_sheet_lock` ke andar.
    """
    from core import leads
    sh = leads._sheet(timeout=120)
    ws = _retry(lambda: sh.worksheet(TAB), label="worksheet(%s)" % TAB)
    ids = list(ids or [])
    if not ids:
        return 0
    rows = [[i] for i in ids]
    with _sheet_lock:
        info = _seed_row_info()
        start = int(info.get("next_row") or 0)
        if start < 2:
            # ledger nahi hai - pehle se likhe hue rows ka andaza lagao
            sent = sent_ids()
            start = max(2, len(sent) + 2)
        need = start + len(rows) - 1
        # ⚠️ Header (row 1) - sirf tab likho jab pehle se nahi hai
        #    (manual push header likh chuka hota hai; auto-push append karta hai)
        if start <= 2 and not int(info.get("header") or 0):
            try:
                _retry(lambda: ws.update("A1", [[HEADER]],
                                         value_input_option="RAW"),
                       label="header")
                info["header"] = 1
            except Exception:
                pass
        try:
            cur = int(getattr(ws, "row_count", 0) or 0)
        except Exception:
            cur = 0
        if cur and cur < need:
            try:
                _retry(lambda: ws.resize(need + 500),
                       label="resize(%d)" % (need + 500),
                       tries=2, wait=3.0)
            except Exception:
                pass
        _retry(lambda: ws.update("A%d" % start, rows,
                                 value_input_option="RAW"),
               label="append @ A%d" % start)
        _save_row_info(next_row=need + 1,
                       max_row=max(int(info.get("max_row") or 0), need),
                       header=int(info.get("header") or 0))
    return len(ids)


def _auto_tick():
    """Pending IDs ko sheet me bhejo (background)."""
    if not AUTO_ON:
        return
    if not available():
        return
    with _lock:
        pend = sorted(_auto_pending)
    if not pend:
        return
    sent = sent_ids()
    new = [b for b in pend if b not in sent]
    if not new:
        with _lock:
            _auto_pending.difference_update(pend)
        _write_lines(PENDING_FILE, [])
        return
    gap = float(os.environ.get("EKART_SHEET_WRITE_GAP", "1.6") or 1.6)
    written = 0
    try:
        for i in range(0, len(new), AUTO_BATCH):
            part = new[i:i + AUTO_BATCH]
            _auto_append(part)
            written += len(part)
            # ⚠️ (09-Dec) ledger append fail ho gaya to IDs dobara push
            #    ho jayenge (sheet me duplicate rows). Isliye fail par
            #    poora ledger atomically rewrite karta hai.
            if not _append_lines(SENT_FILE, part):
                try:
                    allsent = set(sent_ids()) | set(part)
                    _write_lines(SENT_FILE, sorted(allsent))
                except Exception:
                    pass
            _sent_invalidate()
            with _lock:
                _auto_pending.difference_update(part)
                _auto_state["auto_total"] += len(part)
                _auto_state["last_push"] = _stamp()
                _auto_state["next_row"] = int(
                    (_row_info() or {}).get("next_row") or 0)
            # pending file se bheje hue hatao
            pset = set(part)
            rest = [x for x in pending_ids() if x not in pset]
            _write_lines(PENDING_FILE, rest)
            if i + AUTO_BATCH < len(new) and gap > 0:
                time.sleep(gap)
        with _lock:
            _auto_pending.difference_update(new)
            _auto_state["auto_pending"] = len(_auto_pending)
        try:
            from core import actlog
            actlog.note_event("sheet",
                               "auto-push: %d bag ID(s) sheet me likhe" % written,
                               new=written)
        except Exception:
            pass
    except Exception as e:
        with _lock:
            _auto_state["auto_errors"] += 1
        print("[ALL_BAG_IDS] auto-push fail: %s: %s"
              % (type(e).__name__, str(e)[:160]), flush=True)


def _auto_loop():
    """Background thread - pending IDs push karta rehta hai."""
    while True:
        try:
            _auto_wake.wait(30)
            _auto_wake.clear()
            _auto_tick()
            # ── SAFETY NET sweep (08-Dec) ─────────────────────────────────
            # Har path se aayi bag ID push ho - chahe ingest hook se aayi
            # ho ya kisi aur tareeke se (manual import / restore / future
            # code path). Ye har SWEEP_GAP second me chalta hai aur
            # request ko KABHI block nahi karta.
            try:
                _sweep()
            except Exception as e:
                print("[ALL_BAG_IDS] sweep error: %s: %s"
                      % (type(e).__name__, str(e)[:120]), flush=True)
        except Exception as e:
            print("[ALL_BAG_IDS] auto loop error: %s: %s"
                  % (type(e).__name__, str(e)[:140]), flush=True)
            time.sleep(5)


def _sweep(force=False):
    """Safety net - koi bhi naya bag ID sheet me push ho jaaye.

    Sources:
      1) bags.json dataset (RAM-cached - koi extra file read nahi)
      2) shipments table ke sirf NAYE rows (rowid watermark - crores of
         rows par bhi O(naye rows) hi scan hota hai)

    Jo ID ledger (SENT_FILE) me nahi hai -> note_new() -> background
    push thread use sheet me bhej degi.
    """
    if not AUTO_ON:
        return 0
    now = time.time()
    if not force and (now - _sweep_state.get("at", 0)) < SWEEP_GAP:
        return 0
    ids = set()
    _sweep_state["runs"] = int(_sweep_state.get("runs") or 0) + 1
    _full = (FULL_SCAN_EVERY > 0
             and (_sweep_state["runs"] % FULL_SCAN_EVERY) == 0)
    # 1) bags.json dataset (RAM me hai - mtime change pe hi dobara padha
    #    jata hai)
    try:
        bags, _ = store.bag_dataset()
        for b in (bags or []):
            bid = str(b.get("bag_tracking_id") or "").strip().upper()
            if bid:
                ids.add(bid)
    except Exception:
        pass
    # 2) shipments table - naye rows (rowid watermark) + har FULL_SCAN
    #    par POORA distinct bag_id scan (updated rows bhi)
    try:
        conn = sq.connect(sq.DB_FILE)
        if _full:
            try:
                for rr in conn.execute(
                        "SELECT DISTINCT bag_id FROM shipments "
                        "WHERE bag_id IS NOT NULL AND bag_id != ''"):
                    bid = str(rr[0] or "").strip().upper()
                    if bid:
                        ids.add(bid)
            except Exception:
                pass
        last = int(_sweep_state.get("ship_rowid") or 0)
        if not _sweep_state.get("ship_init"):
            # pehli baar: full scan nahi (crores rows par mehna) -
            # baseline = current max rowid (ingest hooks already cover
            # purane rows). ⚠️ flag alag rakha hai - watermark 0 hone par
            # dobara baseline na ho (warna naye rows kabhi na dikhenge).
            r = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM shipments"
                             ).fetchone()
            last = int(r[0] or 0)
            _sweep_state["ship_rowid"] = last
            _sweep_state["ship_init"] = True
        else:
            rows = conn.execute(
                "SELECT rowid, bag_id FROM shipments WHERE rowid > ?",
                (last,)).fetchall()
            mx = last
            for rr in rows:
                try:
                    mx = max(mx, int(rr[0] or 0))
                except Exception:
                    pass
                bid = str(rr[1] or "").strip().upper()
                if bid:
                    ids.add(bid)
            _sweep_state["ship_rowid"] = mx
    except Exception:
        pass
    _sweep_state["at"] = now
    _sweep_state["swept_at"] = _stamp()
    _sweep_state["swept_total"] = len(ids)
    _sweep_state["full_scan"] = bool(_full)
    if not ids:
        return 0
    try:
        sent = sent_ids()
    except Exception:
        sent = set()
    with _lock:
        already = set(_auto_pending)
    fresh = sorted(x for x in ids if x not in sent and x not in already)
    if not fresh:
        return 0
    n = note_new(fresh)
    _sweep_state["found"] = len(fresh)
    print("[ALL_BAG_IDS] sweep: %d naya bag ID mila -> queue me (%d total "
          "IDs dekhe)" % (n, len(ids)), flush=True)
    try:
        from core import actlog
        actlog.note_event("sheet",
                           "auto-push sweep: %d naya bag ID queue me" % n,
                           new=n)
    except Exception:
        pass
    return n


def start_auto():
    """Auto-push thread start karo (app startup me)."""
    global _auto_thread, _sweep_thread
    with _lock:
        if _auto_thread and _auto_thread.is_alive():
            return False
        _auto_thread = threading.Thread(target=_auto_loop, daemon=True,
                                        name="allbagids-auto")
        _auto_thread.start()
    # pending file se queue restore karo
    try:
        rest = pending_ids()
        if rest:
            with _lock:
                _auto_pending.update(rest)
            _auto_wake.set()
    except Exception:
        pass
    # ── SAFETY NET: startup pe ek turant sweep (jo bhi bag ID ledger me
    #    nahi hai - queue me chala jayega). Ye background me hai, request
    #    block nahi hota.
    try:
        t = threading.Thread(target=_sweep, args=(True,), daemon=True,
                             name="allbagids-sweep")
        t.start()
        _sweep_thread = t
    except Exception:
        pass
    return True


def auto_status():
    """Auto-push ka status (UI + logs me dikhta hai)."""
    with _lock:
        d = {
            "enabled": bool(AUTO_ON),
            "available": available(),
            "pending": len(_auto_pending),
            "total": _auto_state.get("auto_total", 0),
            "errors": _auto_state.get("auto_errors", 0),
            "last_push": _auto_state.get("last_push", ""),
            "next_row": _auto_state.get("next_row", 0),
            "running": bool(_auto_thread and _auto_thread.is_alive()),
        }
    try:
        d["sent"] = len(sent_ids())
        d["next_row"] = int((_row_info() or {}).get("next_row") or 0)
        # ⚠️ App restart ke baad RAM counter reset ho jata hai - ledger se
        #    "total" bhi bhar dete hain taaki UI me 0 na dikhe.
        if not d.get("total"):
            d["total"] = d["sent"]
    except Exception:
        pass
    d["swept_at"] = _sweep_state.get("swept_at") or ""
    d["swept_total"] = int(_sweep_state.get("swept_total") or 0)
    d["sweep_found"] = int(_sweep_state.get("found") or 0)
    d["sweep_gap"] = int(SWEEP_GAP)
    return d


def _read_status():
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_status(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = STATUS_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATUS_FILE)
        return True
    except Exception:
        return False


def available():
    """Sheet credentials maujood hain?"""
    try:
        from core import leads
        return bool(leads.sheet_available())
    except Exception:
        return False


def collect_bag_ids():
    """Web ke saare bag IDs (sorted, unique)."""
    ids = set()
    try:
        store.load()
        bags, _ = store.bag_dataset()
        for b in (bags or []):
            bid = str(b.get("bag_tracking_id") or "").strip().upper()
            if bid:
                ids.add(bid)
    except Exception:
        pass
    try:
        conn = sq.connect(sq.DB_FILE)
        for r in conn.execute("SELECT DISTINCT bag_id FROM shipments "
                              "WHERE bag_id IS NOT NULL AND bag_id != ''"):
            bid = str(r[0] or "").strip().upper()
            if bid:
                ids.add(bid)
    except Exception:
        pass
    return sorted(ids)


def status():
    """Last push ka status (file + live job)."""
    d = _read_status()
    with _lock:
        live = dict(_job)
    # ⚠️ file likhne se pehle bhi live job dikhana hai - warna push fail
    #    hone par UI ko "idle" dikhta hai (bug 08-Dec).
    if live.get("running") or live.get("state") not in (None, "", "idle"):
        return live
    return d or {"state": "idle", "ids": 0, "written": 0,
                 "error": "", "running": False}


def _retry(fn, tries=3, wait=4.0, label=""):
    """Sheets API flaky hai - retry ke saath call karo.

    ⚠️ (08-Dec) Google ka "Write requests per minute per user" limit
    (60/min) hit hone par 429 aata hai - tab 65 s wait karna padta hai
    (quota minute me reset hoti hai).
    """
    last = None
    for i in range(max(1, tries)):
        try:
            return fn()
        except Exception as e:
            last = e
            msg = str(e)
            quota = ("429" in msg or "Quota exceeded" in msg
                     or "Rate Limit" in msg or "rateLimitExceeded" in msg)
            print("[ALL_BAG_IDS] %s failed (%s) - retry %d/%d"
                  % (label, str(e)[:160], i + 1, tries), flush=True)
            if i + 1 < tries:
                time.sleep(65.0 if quota else wait * (i + 1))
                if quota:
                    tries = max(tries, 4)
    raise last


def _push(ids, progress=None):
    """IDs ko sheet tab me likho (column A).

    ⚠️ (08-Dec) Hostinger se Sheets API ka behaviour:
       * `values.update` (WRITE) -> 0.5 s me OK
       * `values.get` (READ)     -> 60 s+ TIMEOUT
       * `batchUpdate` (resize)  -> 60 s+ TIMEOUT
       * `batch_clear`           -> 400 Invalid range (gspread bug)
       Is liye: sirf `update` use hota hai, clear nahi - purane rows
       (agar naye se zyada the) khali string se overwrite ho jaate hain.
    """
    from core import leads
    sh = leads._sheet(timeout=120)
    ws = _retry(lambda: sh.worksheet(TAB), label="worksheet(%s)" % TAB)
    rows = [[HEADER]] + [[i] for i in ids]
    need = len(rows)
    # 1) tab bada karo (agar chhota hai) - resize tabhi zaroori hai
    try:
        cur = int(getattr(ws, "row_count", 0) or 0)
    except Exception:
        cur = 0
    if cur < need:
        print("[ALL_BAG_IDS] tab %d rows -> %d rows (resize)"
              % (cur, need), flush=True)
        _retry(lambda: ws.resize(need), label="resize(%d)" % need,
               tries=2, wait=3.0)
    # 2) likho (1000 rows per call) - yehi ek reliable Sheets call hai
    #    ⚠️ Google 60 write-requests/minute allow karta hai - is liye
    #    chunks ke beech thoda gap (default 1.6 s -> ~37 writes/min).
    step = 1000
    gap = float(os.environ.get("EKART_SHEET_WRITE_GAP", "1.6") or 1.6)
    written = 0
    last_resp = {}
    for i in range(0, len(rows), step):
        part = rows[i:i + step]
        if i and gap > 0:
            time.sleep(gap)

        def _up(part=part, i=i):
            return ws.update("A%d" % (i + 1), part, value_input_option="RAW")

        _retry(_up, label="update rows %d" % (i + 1))
        written += len(part)
        if progress:
            try:
                progress(written, need)
            except Exception:
                pass
    # Sheets API se aaya hua response (updatedRange / updatedRows) -
    # proof ke liye status me save karte hain.
    try:
        r = ws.update("A1", [[HEADER]], value_input_option="RAW")
        if isinstance(r, dict):
            last_resp = {"updatedRange": r.get("updatedRange"),
                         "updatedRows": r.get("updatedRows"),
                         "updatedCells": r.get("updatedCells")}
            _LAST["range"] = "%s (%s rows, %s cells)" % (
                r.get("updatedRange"), r.get("updatedRows"),
                r.get("updatedCells"))
    except Exception:
        pass
    # 3) agar pichle push me ZYADA rows the to unhe khali kar do
    #    (purana data na chhoda jaye)
    # ⚠️ max_row bhi dekhna hai - auto-push ne upar ke rows ke BAAD
    #    extra rows likhi hain (unhe bhi saaf karna hai).
    prev = int(_read_status().get("written") or 0)
    try:
        prev = max(prev, int((_row_info() or {}).get("max_row") or 0))
    except Exception:
        pass
    if prev > need:
        extra = prev - need
        blanks = [[""]] * extra
        off = need
        while off < prev:
            part = blanks[off - need:off - need + step]
            if not part:
                break
            _retry(lambda part=part, off=off: ws.update(
                "A%d" % (off + 1), part, value_input_option="RAW"),
                label="clear rows %d" % (off + 1))
            off += len(part)
    return written


def _run(ids):
    def _prog(written, total):
        """UI ko live progress dikhao (har 1,000 rows par)."""
        with _lock:
            _job["written"] = written
            _job["at"] = _stamp()
        try:
            _write_status(status())
        except Exception:
            pass
    try:
        with _sheet_lock:
            written = _push(ids, progress=_prog)
        # Manual push ke baad ledger reset: saare IDs sheet me hain aur
        # next free row = header (row 1) + N IDs + 1.
        try:
            _write_lines(SENT_FILE, sorted(set(ids)))
            _sent_invalidate()
            _save_row_info(next_row=len(ids) + 2, max_row=len(ids) + 1,
                           header=1)
            with _lock:
                _auto_pending.difference_update(set(ids))
            rest = [x for x in pending_ids() if x not in set(ids)]
            _write_lines(PENDING_FILE, rest)
        except Exception:
            pass
        with _lock:
            _job.update({"state": "done", "finished": _stamp(),
                         "ids": len(ids), "written": written, "error": ""})
            _job["last_range"] = _LAST.get("range", "")
    except Exception as e:
        with _lock:
            _job.update({"state": "failed", "finished": _stamp(),
                         "ids": len(ids), "error": "%s: %s"
                         % (type(e).__name__, e)})
    finally:
        with _lock:
            _job["running"] = False
        _write_status(status())


def push(background=True):
    """Saare web bag IDs sheet tab me push karo (manual button).

    background=True (default) -> thread me chalta hai (UI poll karega).
    """
    if not available():
        return {"ok": False,
                "error": "Google Sheet credentials not found on the server"}
    with _lock:
        if _job.get("running"):
            return {"ok": False, "error": "A push is already running",
                    "job": dict(_job)}
        ids = collect_bag_ids()
        if not ids:
            return {"ok": False, "error": "No bag IDs found in the web data"}
        _job.update({"state": "running", "started": _stamp(), "finished": "",
                     "ids": len(ids), "written": 0, "error": "",
                     "running": True, "at": _stamp()})
    if not background:
        _run(ids)
        return {"ok": True, "job": status()}
    t = threading.Thread(target=_run, args=(ids,), daemon=True)
    t.start()
    return {"ok": True, "started": True, "ids": len(ids),
            "hint": "Push chal raha hai - status /api/bags/all-bag-ids",
            "job": status()}
