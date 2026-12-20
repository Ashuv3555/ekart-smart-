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
# ⚠️ (13-Dec round-29) USER RULE: "jo bhi bag IDs jaa rahi hai A column mai
#    automatic B column mai hub name bhi chahiye sath mai aur C column mai
#    hub address bhi chahiye" + "bag ID ka koi date mil sakta hai toh D
#    column mai daalni hai".
HEADER_HUB = "HUB_NAME"
HEADER_HUB_ADDR = "HUB_ADDRESS"
HEADER_DATE = "BAG_DATE"
PRIVATE_DIR = paths.PRIVATE_DIR
# hub-address cache (detail records se banta hai - banna mehnga hai)
HUB_ADDR_CACHE = os.path.join(PRIVATE_DIR, "hub_addresses.json")
HUB_ADDR_TTL = 6 * 3600.0            # 6 ghante baad refresh
STATUS_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_push.json")
# ── AUTO-PUSH ledger (08-Dec) ────────────────────────────────────────────
# Sheet READ abhi down hai (values.get ReadTimeout) - is liye hum khud
# track karte hain: (a) kaunse IDs bhej chuke hain, (b) next free row.
SENT_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_sent.txt")
ROW_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_row.json")
PENDING_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_pending.txt")
# ── DELETED FROM SHEET (user deletion tracking) ──────────────────────────
# User Google Sheet "all_bag_ids" tab se kuch bag IDs delete kar sakta hai.
# Wo IDs is file mein save hoti hain taaki _sweep() unhe wapas na push kare.
DELETED_FROM_SHEET_FILE = os.path.join(PRIVATE_DIR, "deleted_from_sheet.txt")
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

# ── SHEET GROUND TRUTH (09-Dec) ─────────────────────────────────────────
# ⚠️ BUG (09-Dec): auto-push apna "next row" pointer LOCAL file
#    (all_bag_ids_row.json) se chalta tha. Ye pointer sheet ke ASLI
#    last row se PEHLE reh jata tha (manual push ke baad reset ho
#    jata tha) -> auto-push PURANE bag IDs ko OVERWRITE kar deta tha.
#    Natija:
#      * sheet me 12,206 DUPLICATE rows
#      * 393 bag IDs ledger me "sent" par sheet me GAYAB (overwritten)
#      * user ke naye search kiye bags sheet me dikhe hi nahi
#        (ledger "bhej chuka" bolta tha - par sheet me the hi nahi)
#    FIX: sheet ka column A hi GROUND TRUTH hai:
#      * _read_sheet()  -> real IDs + real last row (cached 5 min)
#      * reconcile()    -> ledger ko sheet se MATCH + sheet se gayab
#                         app-IDs ko queue me (self-healing)
#      * rebuild()      -> tab ko CLEAN karta hai (sorted, unique,
#                         koi duplicate nahi)
TRUTH_TTL = float(os.environ.get("EKART_ALL_BAG_IDS_TRUTH_TTL", "300") or 300)
RECONCILE_GAP = float(os.environ.get("EKART_ALL_BAG_IDS_RECONCILE", "900") or 900)
READ_LIMIT = int(os.environ.get("EKART_ALL_BAG_IDS_READ_LIMIT", "200000")
                  or 200000)
# ⚠️ (09-Dec) DATA-LOSS FIX: tail probe. Sheet read ke baad ye window
#    padh kar check karte hain ki `last_row` ke AAGE content to nahi hai.
#    Agar hai -> read PARTIAL (Google truncated) hai -> destructive
#    writes BLOCK. (Bina iske 37,871 bag IDs delete ho gaye the.)
TAIL_PROBE = int(os.environ.get("EKART_ALL_BAG_IDS_TAIL_PROBE", "500") or 500)
# Safety backup - sheet ke saare IDs ki local copy (accident recovery).
SHEET_BACKUP_FILE = os.path.join(PRIVATE_DIR, "all_bag_ids_sheet_backup.txt")
_truth = {"ids": None, "last_row": 0, "at": 0.0, "complete": None}
_sync_state = {"at": 0.0, "runs": 0, "missing": 0, "queued": 0,
               "last_row": 0, "sheet_ids": 0, "error": "", "rebuilt": ""}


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


# ══════════════════════════════════════════════════════════════════════
# SHEET GROUND TRUTH (09-Dec)
# ══════════════════════════════════════════════════════════════════════
# ⚠️ Ye module ka sabse important hissa hai. Pehle app apna "next row"
#    pointer LOCAL file se chalata tha - aur wo sheet ke ASLI last row
#    se peeche reh jata tha. Natija: auto-push purani rows OVERWRITE kar
#    deta tha (12,206 duplicate rows + 393 bag IDs permanently gayab +
#    user ke naye search kiye bags sheet me dikhe hi nahi).
#
#    Naya rule: SHEET ka column A hi single source of truth hai.
#    - _read_sheet() -> real IDs + real last row (5 min cache)
#    - reconcile()   -> ledger ko sheet se MATCH karta hai + sheet se
#                      gayab app-IDs ko queue me daalta hai (self-heal)
#    - rebuild()     -> tab ko saaf karta hai (sorted + unique)
def _read_sheet(force=False, ws=None):
    """Sheet ke column A ke saare IDs + asli last non-empty row.

    ⚠️ Ye Sheets READ hai (values.get) - kabhi kabhi slow/timeout hota
       hai. Is liye:
       * 5 min cache (TRUTH_TTL)
       * fail hone par LAST KNOWN truth return karta hai (fail-open
         taaki auto-push ruk na jaaye)
       * call site par 120 s timeout + retry
    """
    now = time.time()
    with _lock:
        c = _truth.get("ids")
        if (not force and c is not None
                and now - _truth.get("at", 0) < TRUTH_TTL):
            return set(c), int(_truth.get("last_row") or 0)
    ids = set()
    last_row = 0
    rows_seen = 0
    complete = True
    try:
        own = ws is None
        if own:
            from core import leads
            sh = leads._sheet(timeout=120)
            ws = _retry(lambda: sh.worksheet(TAB),
                        label="worksheet(%s)" % TAB)
        vals = _retry(lambda: ws.get("A1:A%d" % READ_LIMIT),
                      label="read col A", tries=2, wait=3.0)
        vals = vals or []
        rows_seen = len(vals)
        for i, row in enumerate(vals, start=1):
            v = str((row[0] if row else "") or "").strip().upper()
            if not v:
                continue
            ids.add(v)
            last_row = i
    except Exception as e:
        print("[ALL_BAG_IDS] sheet read failed: %s: %s"
              % (type(e).__name__, str(e)[:140]), flush=True)
        with _lock:
            c = _truth.get("ids")
            if c is not None:
                return set(c), int(_truth.get("last_row") or 0)
        return set(), 0
    ids.discard(HEADER)
    # ── COMPLETENESS CHECK (09-Dec data-loss fix) ───────────────────────
    # Google kabhi-kabhi PARTIAL values.get bhej deta hai (sirf pehle
    # 16,249 rows). Aise read ko "ground truth" maan kar push/rebuild
    # chalane se SHEET ke 37,871 rows DELETE ho gaye the. Ab:
    #   (a) interior holes  -> read complete nahi maana jata
    #   (b) tail probe      -> last_row ke aage content mila to truncated
    if last_row:
        # ⚠️ tail probe: last_row ke AAGE content mila -> read TRUNCATED
        try:
            probe = ws.get("A%d:A%d" % (last_row + 1, last_row + TAIL_PROBE))
            if any(str((r[0] if r else "") or "").strip()
                   for r in (probe or [])):
                complete = False
        except Exception:
            pass
    # extra safety: pichli read se BAHUT kam rows mile -> shak (shrink)
    try:
        with _lock:
            prev_n = len(_truth.get("ids") or ())
    except Exception:
        prev_n = 0
    if prev_n >= 20 and len(ids) < prev_n * 0.5:
        complete = False
    if not complete:
        print("[ALL_BAG_IDS] WARNING: sheet read INCOMPLETE (rows_seen=%d "
              "last_row=%d) - destructive writes blocked"
              % (rows_seen, last_row), flush=True)
    with _lock:
        _truth["ids"] = ids
        _truth["last_row"] = last_row
        _truth["complete"] = complete
        _truth["at"] = time.time()
    return ids, last_row


def _read_complete():
    """Last sheet read complete tha ya nahi (None = pata nahi).

    ⚠️ (09-Dec) DATA-LOSS GUARD. `False` matlab read truncated/holes
       the - tab koi bhi destructive ya position-changing kaam BAND.
    """
    with _lock:
        return _truth.get("complete")


def _confirmed():
    """IDs jo sheet me CONFIRMED hain (ground truth) - None = unknown.

    ⚠️ Ye sheet column A ka cached read hai. None return karta hai
       matlab "pata nahi" (read fail / abhi tak nahi hua) - us case
       me caller ko ledger (SENT_FILE) par fallback karna chahiye.
    """
    with _lock:
        c = _truth.get("ids")
    if c is None:
        return None
    return set(c)


def _true_last_row(ws, hint=0):
    """Sheet ka ASLI last non-empty row (fresh probe - stale cache nahi).

    ⚠️ (09-Dec) BUG FIX: ye pehle full-column read pe depend karta tha
       (`_read_sheet`) - jo Google PARTIAL return kar sakta hai. Tab
       galat (chhoti) position milti thi -> purani bag IDs OVERWRITE
       ho jati thi. Ab: chhote windows me AAGE scan karte hain jab tak
       khali row na mile - truncation se immune.

    ⚠️ (09-Dec) DATA-LOSS FIX: hint sheet ke last row se PEHLE ho to
       peeche scan karte hain (sheet shrink ho gayi ho to bhi sahi
       position mile).
    """
    probe_rows = int(os.environ.get("EKART_ALL_BAG_IDS_PROBE", "5000") or 5000)

    def _nonempty(row):
        return bool(str((row[0] if row else "") or "").strip())

    def _forward(pos):
        """pos se aage last non-empty row (0 = iske aage kuch nahi)."""
        prev = 0
        while pos <= READ_LIMIT:
            try:
                vals = ws.get("A%d:A%d" % (pos, pos + probe_rows - 1)) or []
            except Exception:
                return prev
            last = 0
            for i, row in enumerate(vals):
                if _nonempty(row):
                    last = pos + i
            if not last:
                return prev
            prev = last
            if vals and _nonempty(vals[-1]):
                pos = last + 1          # window full -> aage dekho
                continue
            return last
        return prev

    try:
        start = max(1, int(hint or 0))
        last = _forward(start)
        if last:
            return last
        if start <= 1:
            return 0
        # sheet hint se PEHLE khatam ho gayi -> peeche scan
        end = start - 1
        while end > 0:
            lo = max(1, end - probe_rows + 1)
            try:
                vals = ws.get("A%d:A%d" % (lo, end)) or []
            except Exception:
                return 0
            for i in range(len(vals) - 1, -1, -1):
                if _nonempty(vals[i]):
                    return lo + i
            end = lo - 1
        return 0
    except Exception as e:
        print("[ALL_BAG_IDS] tail probe failed: %s: %s"
              % (type(e).__name__, str(e)[:120]), flush=True)
    try:
        _ids, last = _read_sheet(force=True, ws=ws)
        return int(last or 0)
    except Exception:
        return 0


# ── HUB NAME + ADDRESS (round-29) ────────────────────────────────────────
def _bag_rows():
    """bags.json ke rows -> {BAG_ID_UPPER: row} (hub name ke liye)."""
    out = {}
    try:
        bags, _idx = store.bag_dataset()
        for b in (bags or []):
            b = b or {}
            bid = str(b.get("bag_tracking_id") or b.get("bag_id")
                      or "").strip().upper()
            if bid:
                out[bid] = b
    except Exception:
        pass
    return out


def _bag_hub(row):
    """Bag record ka hub name - DESTINATION HUB first (user rule round-74).

    Priority: destination_hub_name -> current_hub_name -> source_hub_name -> hub_name -> hub_display_name.
    Ye DESTINATION hub ka naam return karta hai (B column ke liye).
    """
    row = row or {}
    for k in ("destination_hub_name", "current_hub_name",
              "source_hub_name", "hub_name", "hub_display_name"):
        v = str(row.get(k) or "").strip()
        if v:
            return v
    return ""


def _hub_addr_cache_read(force=False):
    """{HUB_UPPER: {hub, address, city}} - detail table se (cached)."""
    try:
        st = os.stat(HUB_ADDR_CACHE)
        fresh = (time.time() - st.st_mtime) < HUB_ADDR_TTL
        if fresh and not force:
            with open(HUB_ADDR_CACHE, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    # rebuild - detail table scan (hub_name/hub_display_name -> address)
    out = {}
    try:
        conn = sq.connect(sq.PII_FILE)
        for (rj,) in conn.execute("SELECT row_json FROM detail"):
            try:
                d = json.loads(rj) if rj else {}
            except Exception:
                continue
            hub = str(d.get("hub_display_name") or d.get("hub_name")
                      or "").strip()
            addr = str(d.get("hub_address") or "").strip()
            if not hub:
                continue
            key = hub.upper()
            rec = out.get(key) or {}
            if not rec.get("hub"):
                rec["hub"] = hub
            if not rec.get("address") and addr:
                rec["address"] = addr
            city = str(d.get("hub_city") or "").strip()
            if not rec.get("city") and city:
                rec["city"] = city
            out[key] = rec
        try:
            conn.close()
        except Exception:
            pass
    except Exception as e:
        print("[ALL_BAG_IDS] hub address scan failed: %s: %s"
              % (type(e).__name__, str(e)[:120]), flush=True)
        return out
    # merge purani cache entries (jo ab detail table me nahi hain)
    try:
        if os.path.exists(HUB_ADDR_CACHE):
            with open(HUB_ADDR_CACHE, encoding="utf-8") as f:
                old = json.load(f)
            for k, v in (old or {}).items():
                if k not in out and isinstance(v, dict):
                    out[k] = v
    except Exception:
        pass
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = HUB_ADDR_CACHE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, HUB_ADDR_CACHE)
    except Exception:
        pass
    return out


def _ship_dates(bag_ids):
    """{BAG_ID_UPPER: "YYYY-MM-DD"} - bag ki shipments ka sabse purana
    scan-date (shipments.latest_update_time ka MIN per bag).

    ⚠️ (13-Dec round-29) USER RULE: "bag ID ka koi date mil sakta hai toh
    check karke D column mai daalni hai". TMS sirf 0.4% bags par
    bag_receive_time deta hai - baaki ke liye hamara apna pehla-scan
    date use hota hai (ek hi SQL query, batch me).
    """
    ids = [str(x or "").strip().upper() for x in (bag_ids or [])
           if str(x or "").strip()]
    if not ids:
        return {}
    out = {}
    conn = None
    try:
        conn = sq.connect(sq.DB_FILE)
        step = 400
        for i in range(0, len(ids), step):
            part = ids[i:i + step]
            qs = ",".join("?" * len(part))
            for bid, v in conn.execute(
                    "SELECT bag_id, MIN(latest_update_time) "
                    "FROM shipments WHERE bag_id IN (%s) "
                    "AND IFNULL(latest_update_time,'') != '' "
                    "GROUP BY bag_id" % qs, part):
                b = str(bid or "").strip().upper()
                d = str(v or "").strip()
                if b and d:
                    out[b] = d[:10]
    except Exception as e:
        print("[ALL_BAG_IDS] ship-date scan failed: %s: %s"
              % (type(e).__name__, str(e)[:120]), flush=True)
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    return out


def _norm_date(v):
    """Kisi bhi date/time string se 'YYYY-MM-DD' (ya jaisa mile)."""
    s = str(v or "").strip()
    if not s:
        return ""
    # "2026-11-30 09:33:32.0" -> "2026-11-30"
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    # "30/11/2026" ya "30-11-2026"
    for sep in ("/", "-"):
        p = s.split(sep)
        if len(p) == 3:
            a, b, c = p[0].strip(), p[1].strip(), p[2].strip()
            if len(a) == 4:
                return "%s-%02d-%02d" % (a, int(b), int(c))
            if len(c) == 4:
                return "%s-%02d-%02d" % (c, int(b), int(a))
    return s[:10]


def _bag_date(bid, row, ship_dates):
    """Bag ki date: pehle TMS bag_receive_time, warna pehla scan-date."""
    row = row or {}
    d = _norm_date(row.get("bag_receive_time"))
    if d:
        return d
    return str(ship_dates.get(str(bid).upper()) or "")


def _sheet_rows(ids):
    """[[bag_id, hub_name, hub_address, bag_date], ...] - sheet ke liye.

    * Hub name bag record se (current -> source -> destination).
    * Hub address detail-table ke hub map se.
    * Bag date TMS bag_receive_time se, na mile to bag ki shipments ka
      sabse purana scan-date (round-29 user rule).
    Na mile to khali string (columns theek rehte hain, row count nahi
    badalta).
    """
    ids = [str(x or "").strip() for x in (ids or []) if str(x or "").strip()]
    if not ids:
        return []
    bidx = _bag_rows()
    amap = {}
    try:
        amap = _hub_addr_cache_read()
    except Exception:
        amap = {}
    sd = _ship_dates(ids)
    # ⚠️ (18-Dec round-74) B column (DESTINATION HUB) fallback - bag
    #    record me hub na ho to shipments table se delivery_hub lo
    #    (round-29 user rule: hub ALWAYS filled - destination preferred).
    _need_hub = [b for b in ids if b.upper() not in bidx]
    _bag_hub_map = {}
    if _need_hub:
        try:
            conn = sq.connect(sq.DB_FILE)
            for i in range(0, len(_need_hub), 500):
                part = _need_hub[i:i + 500]
                marks = ",".join("?" for _ in part)
                for (bid, hub) in conn.execute(
                        "SELECT bag_id, delivery_hub FROM shipments "
                        "WHERE bag_id IN (%s) AND delivery_hub != '' "
                        "LIMIT 5000" % marks, part):
                    k = str(bid or "").strip().upper()
                    if k and k not in _bag_hub_map and hub:
                        _bag_hub_map[k] = str(hub).strip()
            conn.close()
        except Exception:
            pass
    rows = []
    for bid in ids:
        key = bid.upper()
        row = bidx.get(key) or {}
        hub = _bag_hub(row) or _bag_hub_map.get(key, "")
        addr = ""
        if hub:
            rec = amap.get(hub.upper()) or {}
            addr = str(rec.get("address") or "").strip()
        rows.append([bid, hub, addr, _bag_date(bid, row, sd)])
    return rows


def _app_bag_ids():
    """App ke paas jo bag IDs hain - SIRF jin ka tracking data mila hai.

    ⚠️ (19-Dec round-82) USER RULE: "ALL_BAG_IDS tab mai bag ids jo new
    track hoti hai jisme data milta hai vahi jaye uske alava nahi" -
    sirf wohi bag IDs sheet me jayein jinke shipment IDs ka data
    shipments table mein hai (TMS se data aaya ho). Bag ID ke saath
    destination hub name bhi jata hai (_sheet_rows me B column).
    """
    ids = set()
    try:
        bags, _ = store.bag_dataset()
        # Collect all shipment_ids from all bags to check which have data
        all_ship_ids = []
        bag_to_sids = {}
        for b in (bags or []):
            v = str(b.get("bag_tracking_id") or "").strip().upper()
            if v:
                sids = [str(x).strip().upper() for x in (b.get("shipment_ids") or []) if str(x).strip()]
                if sids:
                    bag_to_sids[v] = sids
                    all_ship_ids.extend(sids)
        # Check which shipment_ids actually have data in shipments table
        found_ship_ids = set()
        if all_ship_ids:
            try:
                conn = sq.connect(sq.DB_FILE)
                for i in range(0, len(all_ship_ids), 500):
                    part = all_ship_ids[i:i + 500]
                    marks = ",".join("?" for _ in part)
                    for (sid,) in conn.execute(
                            "SELECT DISTINCT shipment_id FROM shipments "
                            "WHERE shipment_id IN (%s)" % marks, part):
                        if sid:
                            found_ship_ids.add(str(sid).strip().upper())
                conn.close()
            except Exception:
                pass
        # Only return bag IDs whose at least one shipment_id has data
        for bid, sids in bag_to_sids.items():
            if any(sid in found_ship_ids for sid in sids):
                ids.add(bid)
    except Exception:
        pass
    return ids


def reconcile(force=False):
    """Ledger ko SHEET ke saath match karo + missing IDs queue karo.

    Ye self-healing hai:
      * jo ID sheet me hai par ledger me nahi -> ledger me add
      * jo ID ledger me hai par sheet me NAHI hai -> wapas queue
        (pehle ye "sent" bolke permanently gayab ho jate the)
      * pointer (next_row) sheet ke asli last row se set
    """
    now = time.time()
    if (not force and _sync_state.get("at")
            and now - _sync_state["at"] < RECONCILE_GAP):
        return dict(_sync_state)
    sheet_ids, last_row = _read_sheet(force=force)
    if not sheet_ids and not last_row:
        with _lock:
            _sync_state["error"] = "sheet read failed"
        return dict(_sync_state)
    # 1) pointer = sheet ka ASLI last row + 1
    # ⚠️ (09-Dec) DATA-LOSS FIX: agar sheet ka read PARTIAL hai to
    #    last_row UNDERESTIMATE hai. Aise me pointer peeche set karne
    #    se naye IDs purani rows ko OVERWRITE kar dete hain. Is liye
    #    pointer FREEZE + warning (purani position hi rahegi).
    complete = _read_complete()
    if last_row and complete is False:
        print("[ALL_BAG_IDS] WARNING: read incomplete - pointer NOT moved "
              "(sheet last_row=%d, local next_row=%s)"
              % (last_row, _row_info().get("next_row")), flush=True)
        with _lock:
            _sync_state["error"] = "sheet read incomplete - pointer frozen"
    elif last_row:
        with _lock:
            info = _row_info()
            cur_next = int(info.get("next_row") or 0)
            # ⚠️ pointer sheet ke last row se PEHLE hai -> drift hai.
            #    Sheet ki asli position use karo (purani rows overwrite
            #    nahi honi chahiye).
            if cur_next != last_row + 1:
                print("[ALL_BAG_IDS] pointer drift: local next_row=%s "
                      "sheet last_row=%s -> sheet position use kar rahe "
                      "hain" % (cur_next, last_row), flush=True)
            _save_row_info(next_row=last_row + 1, max_row=last_row,
                           header=1)
    # 2) ledger = sheet ke IDs (union - kuch bhi mat kho)
    try:
        led = sent_ids()
        merged = sorted(set(led) | set(sheet_ids))
        if merged != sorted(led):
            _write_lines(SENT_FILE, merged)
            _sent_invalidate()
    except Exception:
        pass
    # 3) app ke bag IDs jo sheet me NAHI hain -> queue (dobara push)
    # ⚠️ force=False: jo ID ledger (sent) ya sheet me pehle se hai, wo
    #    dobara push nahi hoga. User ne sheet se delete kiya hai toh
    #    wo wapas nahi aana chahiye. Sirf NAYE bag IDs (jo kabhi sheet
    #    me nahi the) hi push honge.
    # Google Sheet "bags_creator" tab se bag IDs uthayein - local storage
    # se nahi.
    sheet_bag_ids = set()
    try:
        from core import leads
        sh = leads._sheet(timeout=120)
        ws = sh.worksheet("bags_creator")
        vals = ws.get("B2:CX1000")
        for row in vals or []:
            for cell in row:
                bid = str(cell or "").strip().upper()
                if bid:
                    sheet_bag_ids.add(bid)
    except Exception as e:
        print("[ALL_BAG_IDS] reconcile sheet read failed: %s: %s"
              % (type(e).__name__, str(e)[:140]), flush=True)
        sheet_bag_ids = set()
    missing = sorted(sheet_bag_ids - sheet_ids)
    queued = 0
    if missing:
        queued = note_new(missing, force=False)
    with _lock:
        _sync_state.update({
            "at": now, "runs": int(_sync_state.get("runs") or 0) + 1,
            "missing": len(missing), "queued": queued,
            "last_row": last_row, "sheet_ids": len(sheet_ids),
            "error": ("" if complete is not False else
                      "sheet read incomplete - pointer frozen")})
    print("[ALL_BAG_IDS] reconcile: sheet=%d rows(last=%d) missing=%d "
          "requeued=%d" % (len(sheet_ids), last_row, len(missing), queued),
          flush=True)
    try:
        from core import actlog
        actlog.note_event("sheet",
                           "reconcile: %d missing bag ID(s) re-queued"
                           % queued, new=queued)
    except Exception:
        pass
    if queued:
        _auto_wake.set()
    return dict(_sync_state)


def rebuild(background=True):
    """ALL_BAG_IDS tab ko CLEAN karke dobara banao (sorted + unique).

    ⚠️ Ye DESTRUCTIVE hai - purana content replace hota hai. Is liye:
       * pehle sheet ka content + app ke saare IDs mila kar ek
         UNIQUE sorted list banaya jata hai (kuch bhi delete nahi hota
         - sirf duplicates hatte hain)
       * naye content ko pehle A1 se likha jata hai, phir purane
         extra rows blank kiye jate hain
    """
    if not available():
        return {"ok": False,
                "error": "Google Sheet credentials not found on the server"}
    with _lock:
        if _job.get("running"):
            return {"ok": False, "error": "A push is already running",
                    "job": dict(_job)}
        _job.update({"state": "running", "started": _stamp(), "finished": "",
                     "ids": 0, "written": 0, "error": "", "running": True,
                     "at": _stamp()})
    if not background:
        _rebuild_run()
        return {"ok": True, "job": status()}
    t = threading.Thread(target=_rebuild_run, daemon=True,
                         name="allbagids-rebuild")
    t.start()
    return {"ok": True, "started": True,
            "hint": "Rebuild chal raha hai - status /api/bags/all-bag-ids",
            "job": status()}


def _rebuild_run():
    """Rebuild worker - sheet ko sorted+unique list se replace karo."""
    try:
        with _sheet_lock:
            from core import leads
            sh = leads._sheet(timeout=180)
            ws = _retry(lambda: sh.worksheet(TAB),
                        label="worksheet(%s)" % TAB)
            # 1) purana content + app ke IDs
            old_ids, old_last = _read_sheet(force=True, ws=ws)
            # ⚠️ (09-Dec) DATA-LOSS GUARD: partial/truncated read par
            #    rebuild CHOR DO - warna sheet ke 37,871 rows blank ho
            #    jate hain (all_ids chhota, need chhota, purana content
            #    "extra rows" samajh kar blank kar diya jaata tha).
            if _read_complete() is False:
                raise RuntimeError(
                    "sheet read incomplete - rebuild aborted (data safety)")
            # ── SAFETY BACKUP: sheet ke saare IDs local me save (future
            #    accidents recoverable).
            try:
                _write_lines(SHEET_BACKUP_FILE, sorted(set(old_ids)))
            except Exception:
                pass
            all_ids = set(old_ids) | _app_bag_ids()
            rows_data = sorted(all_ids)
            need = len(rows_data) + 1        # + header
            # 2) header + IDs likho (1000 rows per call)
            #    ⚠️ (13-Dec round-29) ab 4 column:
            #       BAG_ID | HUB_NAME | HUB_ADDRESS | BAG_DATE
            _retry(lambda: ws.update(
                "A1:D1", [[HEADER, HEADER_HUB, HEADER_HUB_ADDR,
                           HEADER_DATE]], value_input_option="RAW"),
                label="header")
            step = 1000
            gap = float(os.environ.get("EKART_SHEET_WRITE_GAP", "1.6") or 1.6)
            written = 0
            for i in range(0, len(rows_data), step):
                part = rows_data[i:i + step]
                _retry(lambda part=part, i=i: ws.update(
                    "A%d" % (i + 2), _sheet_rows(part),
                    value_input_option="RAW"),
                    label="rebuild @ A%d" % (i + 2))
                written += len(part)
                with _lock:
                    _job["written"] = written
                    _job["ids"] = len(rows_data)
                if i + step < len(rows_data) and gap > 0:
                    time.sleep(gap)
            # 3) purane extra rows blank karo (A{need+1} .. old_last)
            #    ⚠️ (13-Dec round-29) ab A:D chaar column blank hote hain
            #    (B/C/D me purana hub/date data bache nahi).
            if old_last > need:
                blank_from = need + 1
                off = blank_from
                while off <= old_last:
                    n = min(step, old_last - off + 1)
                    _retry(lambda off=off, n=n: ws.update(
                        "A%d:D%d" % (off, off + n - 1),
                        [["", "", "", ""]] * n, value_input_option="RAW"),
                        label="clear @ A%d" % off)
                    off += n
            # 4) ledger + pointer reset (sheet ab ground truth hai)
            _write_lines(SENT_FILE, rows_data)
            _sent_invalidate()
            _save_row_info(next_row=need + 1, max_row=need, header=1)
            with _lock:
                _truth["ids"] = set(rows_data)
                _truth["last_row"] = need
                _truth["at"] = time.time()
        with _lock:
            _job.update({"state": "done", "finished": _stamp(),
                         "ids": len(rows_data), "written": written,
                         "error": "", "running": False})
            _sync_state["rebuilt"] = _stamp()
        try:
            from core import actlog
            actlog.note_event("sheet",
                              "rebuild: %d unique bag ID(s) likhe" % written,
                              new=written)
        except Exception:
            pass
    except Exception as e:
        with _lock:
            _job.update({"state": "failed", "finished": _stamp(),
                         "error": "%s: %s" % (type(e).__name__, e),
                         "running": False})
    finally:
        with _lock:
            _job["running"] = False
        _write_status(status())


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


def note_new(bag_ids, force=False):
    """Nayi bag IDs note karo - background thread sheet me bhejegi.

    ⚠️ Ye koi blocking call NAHI hai (ingest fast rahega). IDs ek file
       me pending ke roop me save hote hain - app restart ho jaye tab
       bhi pending queue survive karti hai.

    ⚠️ (09-Dec) BUG FIX - `force=True`: pehle ye function SENT ledger
       se filter karta tha. Reconcile ke baad bhi missing IDs queue
       NAHI hote the - kyunki wo ledger me "sent" ho chuke the (par
       sheet me the hi nahi - overwrite ho gaye the). Is liye ab
       force mode me ledger filter skip hota hai.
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
    if force:
        fresh = sorted({x for x in ids if x not in already})
    else:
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

    ⚠️ (09-Dec) BUG FIX - POINTER DRIFT: local pointer (ROW_FILE) sheet
       ke ASLI last row se peeche reh sakta tha (manual push ke baad).
       Us case me auto-push PURANI bag IDs ko overwrite kar deta tha
       (sheet me 12,206 duplicate rows + 393 IDs gayab). Ab write ki
       position sheet ki ASLI position se aati hai (ground truth).
    """
    from core import leads
    sh = leads._sheet(timeout=120)
    ws = _retry(lambda: sh.worksheet(TAB), label="worksheet(%s)" % TAB)
    ids = list(ids or [])
    if not ids:
        return 0
    # ⚠️ (13-Dec round-29) 4 column per row:
    #    BAG_ID | HUB_NAME | HUB_ADDRESS | BAG_DATE
    try:
        rows = _sheet_rows(ids)
    except Exception as e:
        print("[ALL_BAG_IDS] sheet rows (hub/date) fail: %s: %s"
              % (type(e).__name__, str(e)[:120]), flush=True)
        rows = [[i, "", "", ""] for i in ids]
    with _sheet_lock:
        # ── POSITION: sheet ki ASLI last row (ground truth) ───────────
        # ⚠️ (09-Dec) local pointer drift ho sakta hai (manual push ke
        #    baad pointer reset hota tha jabki sheet me 65,320 rows
        #    the). Local pointer use karne se purani bag IDs overwrite
        #    ho jati thi. Ab: sheet ki asli position authoritative hai.
        # ⚠️ (09-Dec) CACHE STALE BUG: cached last_row bhi stale ho
        #    sakta hai (manual sheet edit / crash). Ab har write se
        #    pehle FRESH tail probe chalta hai - real last row pata
        #    chalega, overwrite ka risk ZERO.
        _sheet_ids, _sheet_last = _read_sheet()
        info = _seed_row_info()
        start = int(info.get("next_row") or 0)
        _sheet_last = _true_last_row(ws, int(_sheet_last or 0))
        if _sheet_last:
            # sheet me already rows hain -> wahin se aage likho
            start = _sheet_last + 1
        if start < 2:
            # ledger nahi hai - pehle se likhe hue rows ka andaza lagao
            sent = sent_ids()
            start = max(2, len(sent) + 2)
        need = start + len(rows) - 1
        # ⚠️ Header (row 1) - sirf tab likho jab pehle se nahi hai
        #    (manual push header likh chuka hota hai; auto-push append karta hai)
        #    ⚠️ (13-Dec round-29) ab 4 column header: A1..D1
        if start <= 2 and not int(info.get("header") or 0):
            try:
                def _hdr4():
                    try:
                        cur = ws.get("A1:D1") or []
                    except Exception:
                        cur = []
                    row = ["", "", "", ""]
                    if cur and cur[0]:
                        for i in range(min(4, len(cur[0]))):
                            row[i] = cur[0][i]
                    for i, h in enumerate((HEADER, HEADER_HUB,
                                           HEADER_HUB_ADDR, HEADER_DATE)):
                        if not str(row[i] or "").strip():
                            row[i] = h
                    ws.update("A1:D1", [row], value_input_option="RAW")
                _retry(_hdr4, label="header(A1:D1)")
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
        # ── TRUTH update: ab sheet me ye rows hain ────────────────────
        with _lock:
            cur_ids = _truth.get("ids")
            if cur_ids is None:
                cur_ids = set()
            _truth["ids"] = set(cur_ids) | set(ids)
            _truth["last_row"] = need
            _truth["at"] = time.time()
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
    # ⚠️ (09-Dec) BUG FIX: pehle ye SENT LEDGER se filter karta tha.
    #    Ledger me "sent" hone ka matlab tha "sheet me hai" - par wo
    #    galat tha (393 IDs ledger me sent the, sheet me the hi nahi -
    #    overwrite ho gaye the). Is liye ab GROUND TRUTH (sheet ka
    #    cached read) se filter karte hain. Ledger sirf tab use hota
    #    hai jab sheet ka read unknown ho.
    conf = _confirmed()
    if conf is None:
        try:
            sent = sent_ids()
        except Exception:
            sent = set()
        new = [b for b in pend if b not in sent]
    else:
        new = [b for b in pend if b not in conf]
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
            # ── SELF-HEAL: ledger ko sheet ke saath match karo ─────────
            # ⚠️ (09-Dec) Ye zaroori hai - pehle ledger "sent" bolke
            #    un IDs ko chhod deta tha jo sheet me actually MISSING
            #    the (overwritten). Reconcile unhe wapas queue karta hai.
            try:
                reconcile()
            except Exception as e:
                print("[ALL_BAG_IDS] reconcile error: %s: %s"
                      % (type(e).__name__, str(e)[:120]), flush=True)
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

    ⚠️ USER RULE: Sirf Google Sheet "bags_creator" tab ki range B2:CX1000
    se bag IDs liye jayengi. Local storage (bags.json / shipments table)
    se koi ID nahi uthayi jayegi. Agar user ne sheet se koi bag ID delete
    kar di hai, wo wapas nahi aayegi.

    Deleted IDs ko `private/deleted_from_sheet.txt` me track kiya jata hai.
    Jab user Google Sheet "all_bag_ids" tab se koi bag ID delete karta hai,
    wo is file mein add hoti hai taaki wo wapas na aaye.
    """
    if not AUTO_ON:
        return 0
    now = time.time()
    if not force and (now - _sweep_state.get("at", 0)) < SWEEP_GAP:
        return 0
    ids = set()
    _sweep_state["runs"] = int(_sweep_state.get("runs") or 0) + 1
    # ⚠️ SIRF Google Sheet "bags_creator" tab ki range B2:CX1000 se bag IDs
    #    uthayein. Local storage (bags.json / shipments table) se kuch bhi
    #    na uthayein.
    try:
        from core import leads
        sh = leads._sheet(timeout=120)
        ws = sh.worksheet("bags_creator")
        # Range B2:CX1000 (row 2 se 1000, column B se CX tak)
        vals = ws.get("B2:CX1000")
        for row in vals or []:
            for cell in row:
                bid = str(cell or "").strip().upper()
                if bid:
                    ids.add(bid)
    except Exception as e:
        print("[ALL_BAG_IDS] sweep sheet read failed: %s: %s"
              % (type(e).__name__, str(e)[:140]), flush=True)
        return 0
    _sweep_state["at"] = now
    _sweep_state["swept_at"] = _stamp()
    _sweep_state["swept_total"] = len(ids)
    _sweep_state["full_scan"] = False
    if not ids:
        return 0
    # ── STEP 6: Data rows taiyaar karo ───────────────────────────────────
    conf = _confirmed()
    if conf is None:
        try:
            sent = sent_ids()
        except Exception:
            sent = set()
        known = sent
    else:
        known = conf
    with _lock:
        already = set(_auto_pending)
    # ⚠️ Deleted IDs ko skip karo (user ne sheet se delete kiya hai)
    deleted_ids = set()
    try:
        with open(DELETED_FROM_SHEET_FILE, encoding="utf-8") as f:
            for line in f:
                bid = str(line or "").strip().upper()
                if bid:
                    deleted_ids.add(bid)
    except Exception:
        pass
    # fresh = sheet mein nahi hai AND deleted_from_sheet.txt mein nahi hai
    fresh = sorted(x for x in ids if x not in known and x not in already and x not in deleted_ids)
    if not fresh:
        return 0
    n = note_new(fresh, force=False)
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
    # ── SELF-HEAL (09-Dec): startup pe RECONCILE - ledger ko sheet ke
    #    saath match karo + jo bag IDs sheet me missing hain unhe wapas
    #    queue karo. Ye background me hai (request block nahi hota).
    try:
        t2 = threading.Thread(target=reconcile, kwargs={"force": True},
                              daemon=True, name="allbagids-reconcile")
        t2.start()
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
    # ── SYNC (ground truth) info ───────────────────────────────────────
    d["sync"] = {
        "runs": int(_sync_state.get("runs") or 0),
        "missing": int(_sync_state.get("missing") or 0),
        "queued": int(_sync_state.get("queued") or 0),
        "sheet_rows": int(_sync_state.get("last_row") or 0),
        "sheet_ids": int(_sync_state.get("sheet_ids") or 0),
        "rebuilt": _sync_state.get("rebuilt") or "",
        "error": _sync_state.get("error") or "",
        "gap": int(RECONCILE_GAP),
    }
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
    """Web ke saare bag IDs (sorted, unique).
    
    ⚠️ Sirf jo bag IDs web dashboard ke "Bags" tab mein dikhte hain,
    wo hi sheet mein jayengi. Local SQLite se nahi - sirf app data se.
    Jo bag ID Google Sheet se delete ki gayi hai, wo wapas nahi aayegi
    (deleted_from_sheet.txt check hota hai).
    """
    ids = set()
    try:
        store.load()
        bags, _ = store.bag_dataset()
        for b in (bags or []):
            bid = str(b.get("bag_tracking_id") or "").strip().upper()
            shipment_ids = b.get("shipment_ids") or []
            # Sirf wo bag IDs jinke paas shipment data hai
            if bid and shipment_ids:
                ids.add(bid)
    except Exception:
        pass
    # ⚠️ Deleted IDs ko skip karo (user ne Google Sheet se delete kiya hai)
    try:
        with open(DELETED_FROM_SHEET_FILE, encoding="utf-8") as f:
            for line in f:
                bid = str(line or "").strip().upper()
                if bid:
                    ids.discard(bid)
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
    """IDs ko sheet tab me likho (column A) - APPEND ONLY (never rewrite).

    ⚠️ (09-Dec) BUG FIX - DATA LOSS (37,871 bag IDs DELETE):
       Purana `_push()` A1 se POORA sheet rewrite karta tha + stale
       pointer (ROW_FILE / push-status "written") se "extra" rows blank
       kar deta tha. Manual "Push" button sirf APP ke ~16,248 IDs deta
       hai -> sheet 16,249 rows tak rewrite + A16250..A54120 blank ->
       37,871 bag IDs PERMANENTLY gayab (sheet + ledger dono).
       Ab: sheet ka current content KABHI rewrite/blank nahi hota.
       Sirf naye (sheet me missing) IDs tail me APPEND hote hain.
    """
    from core import leads
    sh = leads._sheet(timeout=120)
    ws = _retry(lambda: sh.worksheet(TAB), label="worksheet(%s)" % TAB)
    want = sorted({str(x or "").strip().upper() for x in (ids or [])
                   if str(x or "").strip()} - {HEADER})
    if not want:
        return 0
    with _sheet_lock:
        # 1) ground truth (fresh) - kya already sheet me hai?
        sheet_ids, sheet_last = _read_sheet(force=True, ws=ws)
        if _read_complete() is False:
            print("[ALL_BAG_IDS] WARNING: sheet read incomplete - push will "
                  "still proceed (append only, no overwrite)", flush=True)
            # Read incomplete hone par sheet_ids incomplete ho sakta hai,
            # lekin hum abhi bhi append kar sakte hain (duplicate risk hai
            # lekin data loss nahi hoga kyunki append only hai)
            sheet_ids = set()  # empty set - duplicate check nahi ho payega
        missing = [x for x in want if x not in sheet_ids]
        if not missing:
            return 0
        # 2) write position = sheet ki ASLI last row (fresh tail probe)
        last = _true_last_row(ws, int(sheet_last or 0))
        start = int(last or 0) + 1
        if start < 2:
            start = 2
        need = start + len(missing) - 1
        # 3) header (sirf agar pehle se nahi hai)
        #    ⚠️ (13-Dec round-29) ab 4 column: BAG_ID | HUB_NAME |
        #       HUB_ADDRESS | BAG_DATE - B1/C1/D1 bhi set hote hain.
        try:
            head = ws.get("A1:D1") or []
            a1 = str((head[0][0] if head and head[0] else "") or "").strip()
            b1 = str((head[0][1] if head and len(head[0]) > 1 else "") or "").strip()
            c1 = str((head[0][2] if head and len(head[0]) > 2 else "") or "").strip()
            d1 = str((head[0][3] if head and len(head[0]) > 3 else "") or "").strip()
        except Exception:
            a1, b1, c1, d1 = "", "", "", ""
        hdr = []
        if not a1:
            hdr.append("A1")
        if not b1:
            hdr.append("B1")
        if not c1:
            hdr.append("C1")
        if not d1:
            hdr.append("D1")
        if hdr:
            def _hdr():
                vals = ws.get("A1:D1") or []
                row = ["", "", "", ""]
                for i, key in enumerate(("A1", "B1", "C1", "D1")):
                    if key in hdr:
                        row[i] = [HEADER, HEADER_HUB, HEADER_HUB_ADDR,
                                  HEADER_DATE][i]
                    elif vals and vals[0] and i < len(vals[0]):
                        row[i] = vals[0][i]
                ws.update("A1:D1", [row], value_input_option="RAW")
            _retry(_hdr, label="header(A1:D1)")
        # 4) tab bada karo (agar chhota hai)
        try:
            cur = int(getattr(ws, "row_count", 0) or 0)
        except Exception:
            cur = 0
        if cur < need:
            print("[ALL_BAG_IDS] tab %d rows -> %d rows (resize)"
                  % (cur, need), flush=True)
            _retry(lambda: ws.resize(need + 500),
                   label="resize(%d)" % (need + 500), tries=2, wait=3.0)
        # 5) APPEND (1000 rows per call - Google write-quota safe)
        #    ⚠️ Google 60 write-requests/minute allow karta hai - is liye
        #    chunks ke beech thoda gap (default 1.6 s -> ~37 writes/min).
        #    ⚠️ (13-Dec round-29) ab 4 column per row:
        #       BAG_ID | HUB_NAME | HUB_ADDRESS | BAG_DATE
        step = 1000
        gap = float(os.environ.get("EKART_SHEET_WRITE_GAP", "1.6") or 1.6)
        written = 0
        for i in range(0, len(missing), step):
            part = missing[i:i + step]
            if i and gap > 0:
                time.sleep(gap)

            def _up(part=part, off=i):
                rows = _sheet_rows(part)
                if not rows:
                    rows = [[x, "", "", ""] for x in part]
                return ws.update("A%d" % (start + off), rows,
                                 value_input_option="RAW")

            _retry(_up, label="append @ A%d" % (start + i))
            written += len(part)
            if progress:
                try:
                    progress(written, len(missing))
                except Exception:
                    pass
        # 6) pointer + truth update (append ke baad naya last row)
        try:
            info = _row_info()
        except Exception:
            info = {}
        _save_row_info(next_row=need + 1,
                       max_row=max(int(info.get("max_row") or 0), need),
                       header=1)
        with _lock:
            cur_ids = set(_truth.get("ids") or set())
            _truth["ids"] = cur_ids | set(missing)
            _truth["last_row"] = need
            _truth["complete"] = True
            _truth["at"] = time.time()
        # ── LEDGER sync (sheet = truth) ─────────────────────────────────
        # ⚠️ (09-Dec) pehle `_push` ledger update NAHI karta tha -> restore
        #    ke baad ledger sheet se PEECHE reh jata tha. Ab ledger hamesha
        #    sheet ke saath match karta hai (kuch delete nahi hota).
        try:
            with _lock:
                snap = sorted(set(_truth.get("ids") or set()))
            _write_lines(SENT_FILE, snap)
            _sent_invalidate()
        except Exception:
            pass
        # ── SAFETY BACKUP (local copy - future accidents recoverable) ──
        try:
            with _lock:
                snap = sorted(set(_truth.get("ids") or set()))
            _write_lines(SHEET_BACKUP_FILE, snap)
        except Exception:
            pass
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
            # ⚠️ (09-Dec) DATA-LOSS FIX: ledger = sheet truth ∪ pushed
            #    IDs. Pehle sirf `ids` likhi jaati thi -> sheet ke baaki
            #    (push nahi hue) IDs ledger se gayab ho jate the.
            try:
                with _lock:
                    cur = set(_truth.get("ids") or set())
            except Exception:
                cur = set()
            merged = sorted(cur | set(ids))
            _write_lines(SENT_FILE, merged)
            _sent_invalidate()
            with _lock:
                _auto_pending.difference_update(set(ids))
            rest = [x for x in pending_ids() if x not in set(ids)]
            _write_lines(PENDING_FILE, rest)
            # ⚠️ (09-Dec) pointer/truth ko PUSH khud update karta hai
            #    (append-only). Yahan reset KABHI nahi - reset se agla
            #    auto-push purani rows OVERWRITE kar deta tha.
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
        # ⚠️ (09-Dec) manual push ke baad bhi reconcile - taaki ledger
        #    sheet se exactly match kare (self-heal).
        try:
            reconcile(force=True)
        except Exception:
            pass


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
        # ⚠️ (09-Dec) ledger bhi union karo - jo IDs sheet me nahi mile
        #    (delete hue the) wapas push honge (APPEND-only).
        try:
            ids = sorted(set(ids) | set(sent_ids()))
        except Exception:
            pass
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


def restore_missing(ids, background=True):
    """Sheet me MISSING IDs wapas daalna (APPEND-only, safe).

    ⚠️ (09-Dec) 37,871 bag IDs ek destructive manual push se delete ho
       gaye the. Ye function un IDs ko bina kuch kuchh hue wapas sheet
       ke END me APPEND karta hai (purane rows kabhi overwrite nahi).

    ids : list[str] | str (path to a .txt file - one ID per line)
    """
    if isinstance(ids, str):
        p = ids
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                ids = [ln.strip() for ln in f]
        except Exception as e:
            return {"ok": False, "error": "read failed: %s" % e}
    want = sorted({str(x or "").strip().upper() for x in (ids or [])
                   if str(x or "").strip()} - {HEADER})
    if not want:
        return {"ok": False, "error": "no IDs given"}
    if not available():
        return {"ok": False,
                "error": "Google Sheet credentials not found on the server"}
    with _lock:
        if _job.get("running"):
            return {"ok": False, "error": "A push is already running",
                    "job": dict(_job)}
        _job.update({"state": "running", "started": _stamp(), "finished": "",
                     "ids": len(want), "written": 0, "error": "",
                     "running": True, "at": _stamp()})

    def _work():
        def _prog(written, total):
            with _lock:
                _job["written"] = int(written or 0)
                _job["at"] = _stamp()
            try:
                _write_status(status())
            except Exception:
                pass
        try:
            written = _push(want, progress=_prog)
            with _lock:
                _job.update({"state": "done", "finished": _stamp(),
                             "written": int(written or 0), "error": "",
                             "running": False})
        except Exception as e:
            with _lock:
                _job.update({"state": "failed", "finished": _stamp(),
                             "error": "%s: %s" % (type(e).__name__, e),
                             "running": False})
        finally:
            try:
                _write_status(status())
            except Exception:
                pass

    if background:
        t = threading.Thread(target=_work, daemon=True,
                             name="allbagids-restore")
        t.start()
        return {"ok": True, "started": True, "ids": len(want),
                "hint": "Restore chal raha hai - status /api/bags/all-bag-ids"}
    _work()
    return {"ok": True, "job": status()}
