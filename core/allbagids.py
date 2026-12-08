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
except ImportError:                     # direct module import
    from . import paths, sq, store  # type: ignore

TAB = "ALL_BAG_IDS"
HEADER = "BAG_ID"
PRIVATE_DIR = paths.PRIVATE_DIR
STATUS_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_push.json")

_lock = threading.Lock()
_job = {"state": "idle", "started": "", "finished": "", "ids": 0,
        "written": 0, "error": "", "running": False, "at": "",
        "last_range": ""}
_LAST = {"range": ""}


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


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
    prev = int(_read_status().get("written") or 0)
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
        written = _push(ids, progress=_prog)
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
