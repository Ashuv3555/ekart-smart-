"""SUPER BULK BAG IDs - 10,000 se 1,00,000 bag IDs background me check karna.

QUEUE DESIGN (jo user ne maanga tha)
------------------------------------
Poora kaam ek PERSISTENT QUEUE me chalta hai - sirf ek badi list nahi:

    private/bulk_bags_state.json      queue (chunks) + counters
    private/bulk_bags_ids.txt         original bag list (one per line)
    private/bulk_bags_found.txt       jinke record mil gaye
    private/bulk_bags_missing.txt     jo TMS me nahi mile (not found)
    private/bulk_bags_shipments.txt   un bags ke shipment IDs

Queue ka har item = ek CHUNK (300 bag IDs). Worker:

    1. queue se pending chunk uthata hai (6 chunks ek saath),
    2. TMS se data leta hai,
    3. result TURANT save karta hai (found / missing / shipments),
    4. chunk ko "done" mark karta hai aur state file save karta hai,
    5. next chunk uthata hai - yahi loop 1 lakh tak chalta hai.

Is liye:
  * app 45 min par restart ho jaye to queue WAHI se aage chalta hai,
  * ek chunk fail ho to sirf wo chunk retry hota hai - baaki kaam nahi
    rukta,
  * VPN laptop offline ho to job PAUSE ho jata hai (data safe) aur wapas
    aate hi queue aage chalta hai,
  * user ko pata rehta hai: kitne chunks pending, kitne done, kitne fail,
    kitne bags TMS me nahi mile.

⚠️ TMS ka bag/multi-track endpoint ALL-OR-NOTHING hai - batch me ek bhi
   unknown bag ID ho to poora batch 500 "Bags not found!!" de deta hai.
   Is liye `core/tms.py` ka bag_multi_track fail hone par chunk ko AADHE
   me todta hai (dono halves parallel) - ek missing ID poori batch ko
   nahi duba deti.
"""
import json
import os
import threading
import time
from functools import partial

try:
    from core import bagdata, ingest, jobs, paths, sq, store, tms
    from core import isttime
except ImportError:                     # direct module import
    from . import bagdata, ingest, jobs, paths, sq, store, tms  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_state.json")
IDS_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_ids.txt")
FOUND_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_found.txt")
MISSING_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_missing.txt")
# ⚠️ (12-Dec) "Unconfirmed" bag IDs - jinhe TMS ne confirm NAHI kiya
#    (partial / no answer). Ye "missing" NAHI hain - missing ka matlab hai
#    "TMS me exist nahi karta", unconfirmed ka matlab hai "abhi tak pata
#    nahi chala". Alag file me rehte hain taaki admin unhe dekh sake.
UNCONFIRMED_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_unconfirmed.txt")
SHIPMENTS_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_shipments.txt")
# ⚠️ 06-Dec: jin shipment IDs ka check COMPLETE ho chuka hai (found ya
#    confirmed-missing) unka ledger. Bina iske DAILY run har din purane
#    shipments dobara TMS pe bhejta (315K extra calls/day!). Is file se
#    already-checked IDs skip hote hain.
SHIPMENTS_DONE_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_ship_done.txt")
# Confirmed-missing SHIPMENT IDs live separately from missing BAG IDs.
# Bag and shipment identifiers are different domains; one must never be
# used to suppress a lookup in the other.
SHIPMENTS_MISSING_FILE = os.path.join(
    PRIVATE_DIR, "bulk_bags_shipments_missing.txt")
# "Next" list - jab ek search chal rahi ho aur admin nayi list deta hai,
# to wo list yahan rakh di jati hai aur current search khatam hone par
# apne aap chalu ho jati hai (results usi set me add hote hain).
NEXT_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_next.txt")
NEXT_META = os.path.join(PRIVATE_DIR, "bulk_bags_next.json")

# ── DAILY AUTO RUN (06-Dec) ────────────────────────────────────────────────
# User: "humara DAILY 5K BAGS RUN KARNE HAI QUEUE me, aur unki SHIPMENTS
# ko bhi check karna hai - poora process automatic ho."
# MASTER_FILE me admin (ya API) poori list rakhta hai. Har din scheduler
# us list se 5000 UNPROCESSED IDs uthakar bag-multi-track + shipments
# phase chala deta hai. Jo IDs pehle ho chuke hain (found/missing) wo
# skip hote hain - isliye har din naye 5000 hi jate hain.
MASTER_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_master.txt")
DAILY_STATE = os.path.join(PRIVATE_DIR, "bulk_bags_daily.json")
# Admin ne daily auto-run PAUSE kiya hai? (file ki existence = paused)
# Bench / manual test ke time auto-run chalu na ho -> is file se control.
DAILY_PAUSE_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_daily_pause.txt")
# Roz kitne bag IDs (user: 5K)
DAILY_BAGS = int(os.environ.get("EKART_BAGB_DAILY", "5000"))
# Kin local hour se chalao (server UTC hai - 4 UTC = 09:30 IST).
# ⚠️ CATCH-UP: agar is ghante me laptop offline tha to run SKIP hota hai
#    (last_day likha nahi jata) - jaise hi laptop wapas aata hai (09:00
#    IST ke baad), scheduler usi din ka run KAR DETA hai. Isliye ek
#    din ka koi bhi hissa miss nahi hota.
#    EKART_BAGB_DAILY_HOUR=0 -> kisi bhi waqt check karo (manual trigger).
DAILY_HOUR = int(os.environ.get("EKART_BAGB_DAILY_HOUR", "4"))

# ── PREVIOUS LIST ARCHIVE ────────────────────────────────────────────────
# Nayi list start hone se pehle purani list ke results (found / missing /
# shipments / ID list) yahan archive ho jate hain - kabhi wipe nahi hote.
# (Pehle nayi list start karte hi found/missing files khaali ho jate the -
#  purani list ka "not in TMS" data kho jata tha.)
PREV_DIR = os.path.join(PRIVATE_DIR, "bulk_bags_history")
PREV_FOUND = os.path.join(PREV_DIR, "last_found.txt")
PREV_MISSING = os.path.join(PREV_DIR, "last_missing.txt")
PREV_SHIPMENTS = os.path.join(PREV_DIR, "last_shipments.txt")
PREV_IDS = os.path.join(PREV_DIR, "last_ids.txt")
PREV_META = os.path.join(PREV_DIR, "last_meta.json")
# poori history (har list alag file me) - timestamps ke saath
HISTORY_INDEX = os.path.join(PREV_DIR, "index.json")

# 1 TMS call me max kitne bag IDs
BAG_CHUNK = int(os.environ.get("EKART_BAGB_CHUNK", "300"))
# ⚠️ TMS bade batch me data hi nahi deta (HTTP 500 "Bags not found") -
#    ek bag me ~46 shipments hote hain, to 300 bags = ~13,800 shipment
#    records ek call me = response limit CROSS.
# ⚠️ 08-Dec LIVE BENCH (VPN ON) - ROOT CAUSE of "bag search slow":
#    chunk 300 -> 86.5 s / 300 bags, 21 calls, **525 FAILED calls**
#    chunk 100 -> 36.4 s / 300 bags, 300 failed calls
#    chunk  50 -> 29.7 s / 300 bags, 0 failed
#    chunk  25 -> 11.1 s / 300 bags, 0 failed   <-- SWEET SPOT
#    1,000 bags: chunk 25 -> 27.2 s (target < 60 s MET)
# Is liye ladder 25 se shuru hoti hai (seedha split nahi, 1 round trip).
BAG_SIZES = tuple(int(x) for x in os.environ.get(
    "EKART_BAGB_SIZES", "25,15,1").split(",") if str(x).strip())
SHIP_SIZES = tuple(int(x) for x in os.environ.get(
    "EKART_BAGB_SHIP_SIZES", "1000,250,60,1").split(",") if str(x).strip())
# queue se kitne chunks ek saath chalein
# ⚠️ 06-Dec speed fix: 6 -> 24. Worker ke paas 24 proxy threads hain -
#    6 chunks par hum worker ka sirf 25% use kar rahe the (6 concurrent
#    TMS calls). 24 par worker saturated hota hai.
# ⚠️ 08-Dec: ab har queue item (300 IDs) andar se 12 chunks x 25 me
#    jaata hai (1 wave). 24 items parallel = 288 concurrent TMS calls ->
#    MAX_INFLIGHT (100) se oopar -> timeouts + retries. Is liye 6 items
#    (6 x 12 = 72 calls, budget ke andar).
QUEUE_PARALLEL = int(os.environ.get("EKART_BAGB_PARALLEL", "6"))
# ek chunk kitni baar retry ho sakta hai
MAX_TRIES = int(os.environ.get("EKART_BAGB_MAX_TRIES", "3"))
# ⚠️ (12-Dec) Ek SINGLE-ID chunk ko kitni baar retry karna hai jab TMS
#    use confirm hi nahi karta (partial). Is limit ke baad chunk
#    "unconfirmed" ho jata hai.
#    BUG: pehle limit hi nahi thi - unconfirmed chunk "pending" rehta tha
#    aur PHIR SE check hota rahta (1000+ tries). Multi phase kabhi complete
#    nahi hota tha -> shipments phase (All Shipments) kabhi start nahi hota
#    tha aur VPN bandwidth continuously kharch hoti thi.
MAX_CHUNK_TRIES = int(os.environ.get("EKART_BAGB_CHUNK_TRIES", "3"))
# har kitne chunk ke baad bags.json me merge karo (poora file dobara
# likhna padta hai - har chunk par nahi karna)
MERGE_EVERY = int(os.environ.get("EKART_BAGB_MERGE_EVERY", "6"))
# shipments phase: 1 call me kitne tracking IDs
# ⚠️ 06-Dec: 300 -> 1000. TMS multi-track 3000 tak ek call me deta hai
#    (bench: 12 x 3000 = 5997 IDs in 10.4 s). 300 per call me 5,000 bags
#    ke ~50,000 shipments ke liye 167 calls lagte the - 1000 par sirf 50.
SHIP_CHUNK = int(os.environ.get("EKART_BAGB_SHIP_CHUNK", "1000"))
DETAIL_WORKERS = int(os.environ.get("EKART_BAGB_WORKERS", "6"))
DETAIL_BATCH = int(os.environ.get("EKART_BAGB_DETAIL_BATCH", "100"))
DETAIL_TIMEOUT = int(os.environ.get("EKART_BAGB_DETAIL_TIMEOUT", "90"))
# ⚠️ 06-Dec speed fix: ek relay wave me kitne shipment details.
#    Pehle har ID ka apna alag `_proxy()` call tha (1 push + N poll) ->
#    ~2.5 IDs/s. Ab `tms.detail_many` ek push + ek fetch me wave IDs
#    laata hai (worker 32 threads me parallel execute karta hai).
DETAIL_WAVE = int(os.environ.get("EKART_BAGB_DETAIL_WAVE", "24"))

# ── SPEED CONFIG FILE (runtime override without app restart) ─────────────
# private/bulk_bags_speed.json me ye keys ho sakti hain:
#   {"chunk": 25, "parallel": 6, "max_tries": 3, "chunk_tries": 3,
#    "workers": 6, "detail_batch": 100, "detail_wave": 24}
SPEED_CONFIG_FILE = os.path.join(PRIVATE_DIR, "bulk_bags_speed.json")


def _load_speed_config():
    """bulk_bags_speed.json se speed settings lao (env var se pehle priority)."""
    global BAG_CHUNK, QUEUE_PARALLEL, MAX_TRIES, MAX_CHUNK_TRIES
    global DETAIL_WORKERS, DETAIL_BATCH, DETAIL_WAVE
    try:
        import json
        if os.path.exists(SPEED_CONFIG_FILE):
            with open(SPEED_CONFIG_FILE, encoding="utf-8") as f:
                cfg = json.load(f) or {}
            if "chunk" in cfg:
                BAG_CHUNK = int(cfg["chunk"])
            if "parallel" in cfg:
                QUEUE_PARALLEL = int(cfg["parallel"])
            if "max_tries" in cfg:
                MAX_TRIES = int(cfg["max_tries"])
            if "chunk_tries" in cfg:
                MAX_CHUNK_TRIES = int(cfg["chunk_tries"])
            if "workers" in cfg:
                DETAIL_WORKERS = int(cfg["workers"])
            if "detail_batch" in cfg:
                DETAIL_BATCH = int(cfg["detail_batch"])
            if "detail_wave" in cfg:
                DETAIL_WAVE = int(cfg["detail_wave"])
    except Exception:
        pass


_load_speed_config()

MAX_BAGS = int(os.environ.get("EKART_BAGB_MAX_BAGS", "100000"))

# Relay priority lane ka naam - jab ye job chalti hai to VPN laptop ka
# relay isi ke liye reserved hota hai (doosre jobs wait karti hain).
LANE = "bulkbags"
# ⚠️ (07-Dec) DURABLE admin-stop flag (separate file - state JSON se safe)
FLAG = "bulk-bags.stopped"

_lock = threading.Lock()
_run_lock = threading.Lock()
_cancel = threading.Event()


# ── file helpers ─────────────────────────────────────────────────────────
def _stamp():
    return isttime.stamp()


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


def _read_json(path, default=None):
    return _read(path, default if default is not None else {})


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


def _append_lines(path, ids):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(ids))
            if ids:
                f.write("\n")
        return True
    except Exception:
        return False


# ── previous list archive ─────────────────────────────────────────────────
def archive_current(reason="new list"):
    """Current list ke results archive karo (WIPE kabhi nahi hota).

    Nayi list start hone par purani list ka found / missing / shipments
    data private/bulk_bags_history/ me chala jaata hai - user ka
    "not in TMS" list safe rehta hai aur download hota reh sakta hai.
    """
    try:
        os.makedirs(PREV_DIR, exist_ok=True)
    except Exception:
        return {"ok": False}
    found = _read_lines(FOUND_FILE)
    missing = _read_lines(MISSING_FILE)
    ships = _read_lines(SHIPMENTS_FILE)
    ids = _read_lines(IDS_FILE)
    if not (found or missing or ships or ids):
        return {"ok": True, "skipped": "nothing to archive"}
    stamp = _stamp().replace(":", "").replace(" ", "_")
    try:
        if ids:
            _write_lines(os.path.join(PREV_DIR, "ids_%s.txt" % stamp), ids)
        if missing:
            _write_lines(os.path.join(PREV_DIR, "missing_%s.txt" % stamp),
                         missing)
        if found:
            _write_lines(os.path.join(PREV_DIR, "found_%s.txt" % stamp), found)
        if ships:
            _write_lines(os.path.join(PREV_DIR, "shipments_%s.txt" % stamp),
                         ships)
    except Exception:
        pass
    # "last" pointers (latest purani list)
    _write_lines(PREV_IDS, ids)
    _write_lines(PREV_FOUND, found)
    _write_lines(PREV_MISSING, missing)
    _write_lines(PREV_SHIPMENTS, ships)
    meta = {"archived": _stamp(), "reason": reason, "total": len(ids),
            "found": len(found), "missing": len(missing),
            "shipments": len(ships)}
    _write_json(PREV_META, meta)
    # history index (har list ka record)
    idx = _read(HISTORY_INDEX, {})
    if not isinstance(idx, dict):
        idx = {}
    idx.setdefault("lists", [])
    idx["lists"].append(meta)
    idx["lists"] = idx["lists"][-50:]
    idx["updated"] = _stamp()
    _write_json(HISTORY_INDEX, idx)
    print("[BULKBAGS] previous list archived - %d IDs (%d found, %d missing)"
          % (len(ids), len(found), len(missing)), flush=True)
    return {"ok": True, **meta}


def history():
    """Purani lists ka record + last archived missing IDs."""
    idx = _read(HISTORY_INDEX, {})
    if not isinstance(idx, dict):
        idx = {}
    return {"lists": idx.get("lists") or [],
            "last": _read(PREV_META, {}),
            "last_missing": _read_lines(PREV_MISSING),
            "last_found": _read_lines(PREV_FOUND)}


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


# ── queue helpers ────────────────────────────────────────────────────────
def _build_queue(total, chunk):
    """Chunks ka list - har item ek TMS call (300 IDs).

    item = {"i": start index, "n": count, "step": size level, ...}
    step 0 = 300 IDs, step 1 = 75, step 2 = 15, step 3 = 1
    """
    q = []
    i = 0
    while i < total:
        q.append({"i": i, "n": min(chunk, total - i), "step": 0, "tries": 0,
                  "state": "pending", "found": 0, "missing": 0})
        i += chunk
    return q


def _queue_stats(q):
    d = {"total": len(q), "pending": 0, "done": 0, "failed": 0, "skipped": 0,
         "recheck": 0, "recheck_ids": 0, "unconfirmed": 0}
    for c in q:
        s = c.get("state") or "pending"
        if s in d:
            d[s] += 1
        else:
            d["pending"] += 1
        if c.get("ids") is not None and s == "pending":
            d["recheck"] += 1
            d["recheck_ids"] += len(c.get("ids") or [])
    return d


def _size_for(item, sizes):
    """Item ke liye chunk size (step ke hisaab se)."""
    step = int(item.get("step") or 0)
    if not sizes:
        return BAG_CHUNK
    step = max(0, min(step, len(sizes) - 1))
    return int(sizes[step])


def _item_ids(item, source):
    """Item ke bag/shipment IDs (range ya explicit list)."""
    if item.get("ids") is not None:
        return list(item.get("ids") or [])
    i = int(item.get("i") or 0)
    n = int(item.get("n") or 0)
    return list(source[i:i + n]) if n else []


# ── status ───────────────────────────────────────────────────────────────
def status():
    """Super bulk bag job ka current state."""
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
    st.setdefault("phase", "idle")           # multi|follow|detail|done
    st.setdefault("total", 0)
    st.setdefault("done", 0)
    st.setdefault("found", 0)
    st.setdefault("missing", 0)
    # ⚠️ (12-Dec) "unconfirmed" - TMS ne confirm nahi kiya (missing NAHI)
    st.setdefault("unconfirmed", 0)
    st["unconfirmed_ids"] = len(_read_lines(UNCONFIRMED_FILE))
    st["unconfirmed_file"] = UNCONFIRMED_FILE
    st.setdefault("errors", 0)
    st.setdefault("ship_total", 0)
    st.setdefault("ship_done", 0)
    st.setdefault("ship_found", 0)
    st.setdefault("ship_missing", 0)
    st.setdefault("cursor", 0)
    st.setdefault("with_shipments", True)
    st.setdefault("with_detail", False)
    st.setdefault("detail_done", 0)
    st.setdefault("detail_pending", 0)
    st.setdefault("calls", 0)
    st.setdefault("split", 0)
    # ⚠️ (12-Dec) recheck round info - "known missing" IDs dobara poochhe
    #    gaye (Bags Creator auto-recheck loop).
    st["recheck"] = bool(st.get("recheck"))
    st["recheck_count"] = len(st.get("recheck_ids") or [])
    st["state_file"] = STATE_FILE
    st["max_bags"] = MAX_BAGS
    st["chunk_size"] = BAG_SIZES[0] if BAG_SIZES else BAG_CHUNK
    st["sizes"] = list(BAG_SIZES)
    st["parallel"] = QUEUE_PARALLEL
    st["max_tries"] = MAX_TRIES
    st["chunk_tries"] = MAX_CHUNK_TRIES
    st["workers"] = DETAIL_WORKERS
    st["detail_batch"] = DETAIL_BATCH
    st["detail_wave"] = DETAIL_WAVE
    st["speed_config_file"] = SPEED_CONFIG_FILE
    # purani list ka archive (kabhi wipe nahi hota - nayi list par shift)
    try:
        h = history()
        st["history"] = h.get("lists") or []
        st["prev_missing"] = len(h.get("last_missing") or [])
        st["prev_total"] = (h.get("last") or {}).get("total") or 0
        st["prev_found"] = len(h.get("last_found") or [])
    except Exception:
        st["history"] = []
        st["prev_missing"] = 0
        st["prev_total"] = 0
        st["prev_found"] = 0
    st["queue_stats"] = _queue_stats(st.get("queue") or [])
    st["ship_queue_stats"] = _queue_stats(st.get("ship_queue") or [])
    # next list (queued) ka info - UI me dikhane ke liye
    nxt = _read_lines(NEXT_FILE)
    if nxt:
        meta = _read(NEXT_META, {})
        st["next_total"] = len(nxt)
        st["next_queued"] = meta.get("queued") or ""
    else:
        st["next_total"] = 0
    return st


# ── start / cancel / resume / clear ──────────────────────────────────────
def start(bag_ids=None, with_shipments=True, with_detail=False,
          recheck=False):
    """Super bulk bag search start (background job).

    Agar ek search pehle se chal rahi hai to nayi list "next" me rakh di
    jati hai - current search khatam hone par wo apne aap chalu ho jati
    hai. (Pehle nayi list chup-chaap ignore ho jati thi aur UI galat
    message dikhata tha - user ko pata hi nahi chalta tha.)

    ⚠️ (12-Dec) recheck=True -> "known missing" IDs dobara TMS se poochhe
       jate hain (normal run me wo KABHI dobara nahi bhejte - 06-Dec ka
       speed fix). Bags Creator ka auto-recheck loop isi se kaam karta
       hai: sheet ke bag IDs jinse data nahi aaya, unhe round baar round
       dobara check karna hai jab tak data na aa jaaye.
    """
    return _start(bag_ids, with_shipments, with_detail,
                  continue_results=False, recheck=recheck)


def _start(bag_ids=None, with_shipments=True, with_detail=False,
           continue_results=False, force=False, recheck=False):
    """Asli start. continue_results=True -> purane found/missing rakh ke
    nayi list usi set me add hoti hai (chained job).
    recheck=True -> purane found/missing/shipments files BHI rehte hain
    (archive/clear nahi hote) aur is list ke IDs known-missing se hat kar
    dobara TMS se poochhe jate hain."""
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    bags = parse_bags(bag_ids)
    if not bags:
        return {"ok": False, "error": "No bag IDs found in the list"}
    cur = _read_lines(IDS_FILE)
    if bags == cur and not recheck:
        # bilkul wahi list pehle se chal rahi hai - kuch nahi karna
        return {"ok": True, "already": True, "bags": status()}
    st = _read_state()
    cancelled = (st.get("error") or "") == "cancelled by admin"
    active = (not force and not cancelled
              and st.get("status") in ("running", "paused") and bool(cur))
    if active:
        # nayi list -> "next" me rakh do (current job khatam hone par chalu)
        _write_lines(NEXT_FILE, bags)
        _write_json(NEXT_META, {"with_shipments": bool(with_shipments),
                                "with_detail": bool(with_detail),
                                "recheck": bool(recheck),
                                "queued": _stamp(), "total": len(bags)})
        print("[BULKBAGS] next list queued (%d IDs) - current job khatam "
              "hone par ye chalu hogi" % len(bags), flush=True)
        return {"ok": True, "queued": True, "next_total": len(bags),
                "bags": status(),
                "message": "The list is queued and starts automatically after "
                           "the current search finishes."}
    _cancel.clear()
    # ⚠️ (08-Dec) NAYA run = admin ka explicit intent -> purana durable
    #    "stopped" flag hata do (nahi to daily auto-run block hota rahega).
    try:
        from core import flags
        flags.clear_flag(FLAG)
    except Exception:
        pass
    if not continue_results and not recheck:
        # ⚠️ nayi list = purani list ka data pehle ARCHIVE karo (wipe nahi).
        #    (Order zaroori hai - nayi ID list likhne se PEHLE archive karo,
        #     warna archive me nayi list archive ho jayegi.)
        archive_current("new list started")
    _write_lines(IDS_FILE, bags)
    if not continue_results and not recheck:
        _write_lines(FOUND_FILE, [])
        _write_lines(MISSING_FILE, [])
        _write_lines(UNCONFIRMED_FILE, [])
        _write_lines(SHIPMENTS_FILE, [])
    st = {
        "status": "running", "phase": "multi",
        "started": _stamp(), "updated": _stamp(),
        "total": len(bags), "cursor": 0, "done": 0,
        # ⚠️ Ye counters ISI RUN ke hain (continue_results me cumulative
        #    nahi) - warna progress bar 100% se upar chala jata hai
        #    (pehle ka found + is run ka found).
        "found": 0,
        "missing": 0,
        "unconfirmed": 0,
        "found_total": len(set(_read_lines(FOUND_FILE))) if (continue_results
                                                             or recheck) else 0,
        "missing_total": len(set(_read_lines(MISSING_FILE))) if (continue_results
                                                                 or recheck) else 0,
        "errors": 0, "calls": 0, "split": 0,
        "with_shipments": bool(with_shipments),
        "with_detail": bool(with_detail),
        "ship_total": 0, "ship_done": 0, "ship_found": 0,
        "ship_missing": 0,
        "detail_done": 0, "detail_pending": 0,
        "queue": _build_queue(len(bags), BAG_CHUNK),
        "ship_queue": [],
        "finished": "", "error": "",
        "admin_stopped": False,
    }
    if recheck:
        # ⚠️ (12-Dec) recheck round: in IDs ko known-missing se hat kar
        #    dobara TMS se poochha jayega (multi phase me).
        st["recheck"] = True
        st["recheck_ids"] = list(bags)
    _write_state(st)
    job_id = jobs.start(_run, kind="bulk-bags",
                        meta={"bags": len(bags),
                              "with_shipments": bool(with_shipments),
                              "continued": bool(continue_results)})
    return {"ok": True, "job_id": job_id, "total": len(bags), "bags": status()}


def cancel():
    """Chalu job rok do (jo data save ho chuka hai wahi rahega).

    ⚠️ `admin_stopped` flag DURABLE hai - isko koi bhi phase ka
       `st["error"] = ""` wipe NAHI kar sakta. Isse auto-resume /
       watchdog job ko dobara nahi chala sakta jab tak admin khud
       Resume na dabaye.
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
        flags.set_flag(FLAG, True, note="admin stopped the bulk-bags queue")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    return {"ok": True, "bags": status()}


def resume():
    """Paused job wapas chalao (queue + list file se)."""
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
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)          # durable flag hatao
    except Exception:
        pass
    _cancel.clear()
    job_id = jobs.start(_run, kind="bulk-bags",
                        meta={"bags": st.get("total") or 0, "resumed": True})
    return {"ok": True, "job_id": job_id, "bags": status()}


def clear():
    """History + list files hatao (shipment data nahi hatta).

    ⚠️ Delete karne se pehle results archive karo - user ka "not in TMS"
    list kho na jaaye.
    """
    _cancel.set()
    try:
        archive_current("history cleared")
    except Exception:
        pass
    for p in (STATE_FILE, IDS_FILE, FOUND_FILE, MISSING_FILE, SHIPMENTS_FILE,
              UNCONFIRMED_FILE, NEXT_FILE, NEXT_META):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    return {"ok": True}


# ── worker ───────────────────────────────────────────────────────────────
def _run(progress):
    next_job = None
    result = {}
    # ── relay priority lane ─────────────────────────────────────────
    # VPN laptop ek time me ek hi kaam karta hai. Bulk bag search ko
    # exclusive lane do - baaki jobs (pull/import/contact/bag-follow)
    # wait karein, warna har call 2-4 min me TIMEOUT ho jati hai aur
    # koi data hi nahi aata.
    tms.hold_priority(LANE)
    try:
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
                    st["admin_stopped"] = True
                elif st.get("phase") == "done":
                    st["status"] = "done"
                    st["finished"] = _stamp()
                else:
                    st["status"] = "paused"
                    if not st.get("error"):
                        st["error"] = "the relay / TMS did not answer - paused"
                _write_state(st)
                try:
                    store.clear_cache()
                except Exception:
                    pass
                result = {"total": st.get("total"), "done": st.get("done"),
                          "found": st.get("found"), "missing": st.get("missing"),
                          "errors": st.get("errors"),
                          "ship_total": st.get("ship_total"),
                          "ship_done": st.get("ship_done"),
                          "status": st.get("status")}
                # search khatam ho gayi -> "next" list ko chalu karo
                # (lock bahar release hone ke baad - warna start() use
                #  "already" samajh lega)
                if st.get("status") == "done":
                    nxt = _read_lines(NEXT_FILE)
                    if nxt:
                        meta = _read(NEXT_META, {})
                        _write_lines(NEXT_FILE, [])
                        _write_json(NEXT_META, {})
                        next_job = (nxt, meta)
            except Exception as e:
                st["status"] = "paused"
                st["error"] = "%s: %s" % (type(e).__name__, e)
                _write_state(st)
                raise
    finally:
        # relay ka reservation chhodo - doosre jobs ab chal sakein
        tms.release_priority(LANE)
    # ── lock release ke baad ───────────────────────────────────────────
    if next_job:
        nxt, meta = next_job
        print("[BULKBAGS] current search done - next list start (%d IDs)"
              % len(nxt), flush=True)
        try:
            _start(nxt, meta.get("with_shipments", True),
                   bool(meta.get("with_detail")), continue_results=True,
                   recheck=bool(meta.get("recheck")))
        except Exception as e:
            print("[BULKBAGS] next list start failed: %s" % e, flush=True)
    return result


def _worker_check(st):
    """VPN laptop worker online hai? Nahi to False (job pause)."""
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
        print("[BULKBAGS] paused - %s" % st["error"], flush=True)
        return False
    return True


def _phase_multi(st, bags, progress):
    """Bag IDs -> TMS bag records (QUEUE se, chunk by chunk)."""
    queue = st.get("queue") or []
    known_missing = set(_read_lines(MISSING_FILE))
    # ⚠️ (12-Dec) logged_missing = MISSING_FILE me ALREADY likhe gaye IDs.
    #    Recheck round me `known_missing` se IDs hat jaate hain (dobaara
    #    TMS se poochhne ke liye) - lekin file me dobara LIKHE nahi jaate
    #    (warna file duplicate lines se bhar jaati hai).
    logged_missing = set(known_missing)
    # ⚠️ (12-Dec) RECHECK round: is list ke IDs known-missing se hata do -
    #    warna 06-Dec ka speed fix unhe dobara TMS ko bhejega hi nahi
    #    (aur "baar baar recheck" ka maqsad hi poora nahi hoga).
    recheck_ids = set(st.get("recheck_ids") or [])
    if recheck_ids:
        known_missing -= recheck_ids
        st["recheck_count"] = len(recheck_ids)
        print("[BULKBAGS] recheck round - %d ID(s) dobara TMS se poochhe "
              "ja rahe hain" % len(recheck_ids), flush=True)
    # ⚠️ 06-Dec speed fix: CONFIRMED-missing bag IDs (jinke liye TMS ne
    #    single-ID probe par bola "not found") dobara TMS ko NAHI bhejte.
    #    Pehle har run me wahi galat IDs phir se jaate the -> chunk fail ->
    #    split ladder (1-2 min per chunk). Filtering `_run_chunks` me hoti
    #    hai (range items ka index toota nahi).
    if not queue:
        queue = _build_queue(len(bags), BAG_CHUNK)
        st["queue"] = queue
        st["skipped_known_missing"] = len(known_missing)
        _write_state(st)
    st["phase"] = "multi"
    _write_state(st)
    known_found = set(_read_lines(FOUND_FILE))
    pending_merge = {}
    merged = 0
    _merge_at = [0.0]          # last dashboard-merge time (throttle)
    # ⚠️ (12-Dec) "unconfirmed" bag IDs - TMS ne inhe confirm nahi kiya.
    #    Ye MISSING nahi hote (missing = TMS me exist nahi karta).
    unconfirmed_ids = set(_read_lines(UNCONFIRMED_FILE))
    st["unconfirmed"] = len(unconfirmed_ids)

    while True:
        if _cancel.is_set():
            return
        pend = [c for c in queue if (c.get("state") or "pending") == "pending"]
        if not pend:
            break
        if not _worker_check(st):
            return
        batch = pend[:QUEUE_PARALLEL]

        def _apply(c, recs, miss, part, stats):
            """Ek chunk ka result apply - turant file + live progress.

            ⚠️ Pehle poora parallel batch (6 chunks) khatam hone ke baad
            hi state update hota tha - progress bar 10-15 min "stuck"
            dikhta tha. Ab har chunk ke turant baad: file me likha jata
            hai, dashboard merge hota hai aur progress update hota hai.
            """
            nonlocal merged, pending_merge
            c["found"] = len(recs)
            c["missing"] = len(miss)
            if recs:
                pending_merge.update(recs)
                found_ids = sorted(x for x in recs.keys()
                                   if x not in known_found)
                if found_ids:
                    known_found.update(found_ids)
                    _append_lines(FOUND_FILE, found_ids)
                st["found"] = (st.get("found") or 0) + len(recs)
                st["found_total"] = (st.get("found_total") or 0) + len(recs)
                # bag ke shipment IDs bhi collect karo (follow phase ke liye)
                sids = []
                for b in recs.values():
                    sids.extend(bagdata.shipment_ids(b))
                if sids:
                    # Exclusions are removed before the shipment phase can
                    # build a TMS bulk-search queue.
                    visible = store.filter_visible_ids(sids)
                    hidden = len(sids) - len(visible)
                    if hidden:
                        st["shipment_excluded"] = (st.get("shipment_excluded") or 0) + hidden
                    if visible:
                        _append_lines(SHIPMENTS_FILE, sorted(set(visible)))
            if miss:
                # ⚠️ (12-Dec) sirf NAYA missing likho - pehle se file me
                #    hua ID dobara mat likho (recheck rounds me file
                #    duplicate lines se bhar jaati thi).
                fresh = sorted(set(miss) - logged_missing)
                logged_missing.update(miss)
                known_missing.update(miss)
                if fresh:
                    _append_lines(MISSING_FILE, fresh)
                # ⚠️ Counter poore round ka hai (fresh nahi) - recheck
                #    round me dobara confirm hue IDs bhi "checked" hain,
                #    warna progress 0/2 dikhta rahta.
                st["missing"] = (st.get("missing") or 0) + len(miss)
                st["missing_total"] = len(logged_missing)
            # ── PARTIAL: inke liye data nahi aaya - chhote chunk me ────
            #    dobara check karenge (queue me hi - kaam chalta rahe)
            if part:
                step = int(c.get("step") or 0)
                nxt = step + 1
                if nxt < len(BAG_SIZES):
                    size = BAG_SIZES[nxt]
                    pl = sorted(part)
                    for i in range(0, len(pl), size):
                        queue.append({"ids": pl[i:i + size], "step": nxt,
                                      "state": "pending", "found": 0,
                                      "missing": 0, "tries": 0})
                    c["state"] = "done"
                else:
                    # Sab chhote chunks try ho gaye par TMS ne confirm nahi
                    # kiya. ⚠️ (12-Dec) BUG FIX: ye chunk "pending" rehta tha
                    # aur PHIR SE check hota rahta (1000+ tries) - multi phase
                    # kabhi complete nahi hota tha, shipments phase start
                    # nahi hota tha aur VPN bandwidth kharch hoti thi.
                    # Ab limited retry ke baad chunk "unconfirmed" ho jata
                    # hai - job aage badhta hai, IDs alag file me save hoti
                    # hain (missing NAHI - confirm nahi hua).
                    c["tries"] = c.get("tries", 0) + 1
                    if c["tries"] >= MAX_CHUNK_TRIES:
                        c["state"] = "unconfirmed"
                        _new_unc = sorted(set(part) - unconfirmed_ids)
                        if _new_unc:
                            unconfirmed_ids.update(_new_unc)
                            _append_lines(UNCONFIRMED_FILE, _new_unc)
                        st["unconfirmed"] = len(unconfirmed_ids)
                        print("[BULKBAGS] %d ID(s) unconfirmed (TMS ne confirm "
                              "nahi kiya) - inhe unconfirmed list me rakha"
                              % len(part or []), flush=True)
                    else:
                        c["state"] = "pending"
            else:
                c["state"] = "done"
            st["calls"] = (st.get("calls") or 0) + int(stats.get("calls") or 0)
            st["split"] = (st.get("split") or 0) + int(stats.get("split") or 0)
            merged += 1
            # ── LIVE PROGRESS (har chunk ke turant baad) ───────────────
            st["queue"] = queue
            st["done"] = min(int(st.get("total") or 0),
                             int(st.get("found") or 0) +
                             int(st.get("missing") or 0) +
                             int(st.get("unconfirmed") or 0))
            st["cursor"] = st["done"]
            st["updated"] = _stamp()
            _write_state(st)
            # dashboard me turant dikhao (throttled - 20 s me max 1 merge)
            now_t = time.time()
            if pending_merge and (now_t - _merge_at[0] >= 20):
                _merge_at[0] = now_t
                try:
                    ingest.merge_bags(pending_merge, store.DATA_DIR)
                    pending_merge = {}
                    merged = 0
                    store.clear_cache()
                except Exception as e:
                    print("[BULKBAGS] merge failed: %s" % e, flush=True)
            if progress:
                progress(st["done"], st.get("total") or 0, "bag records")

        results, fatal, transient = _run_chunks(
            batch, bags,
            partial(tms.bag_multi_track, owner=LANE,
                    stop_check=_cancel.is_set),
            BAG_SIZES, known_missing, on_chunk=_apply)
        # ⚠️ Transient error (1 hiccup) - chunk retry hoga, job rukega
        #    nahi. Agar poori round me kuch bhi na mile to 3 round baad
        #    pause (real failure samajh ke).
        if transient and not results:
            st["err_rounds"] = int(st.get("err_rounds") or 0) + 1
            if st["err_rounds"] > MAX_TRIES:
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("the relay / TMS did not answer - the bulk bag "
                               "search is paused and your bag list is safe.")
                _write_state(st)
                print("[BULKBAGS] paused - %s" % st["error"], flush=True)
                return
            print("[BULKBAGS] transient relay error (round %d) - retrying"
                  % st["err_rounds"], flush=True)
            time.sleep(15)
        else:
            st["err_rounds"] = 0
        # ⚠️ Chunk results already apply ho chuke hain (on_chunk=_apply
        #    me - har chunk turant file + progress update) - is liye yahan
        #    dobara process nahi karte (double count hota).
        # queue ka hissa update
        st["queue"] = queue
        # done = jinke liye result confirm ho gaya (found + not found +
        # unconfirmed - unconfirmed ka matlab "check ho gaya par TMS ne
        # confirm nahi kiya", wo bhi processed hi hai)
        st["done"] = min(int(st.get("total") or 0),
                         int(st.get("found") or 0) +
                         int(st.get("missing") or 0) +
                         int(st.get("unconfirmed") or 0))
        st["cursor"] = st["done"]
        if not st.get("admin_stopped"):
            st["error"] = ""
        _write_state(st)
        # bags.json me merge (poora file dobara likhna padta hai - batch me)
        if len(pending_merge) >= 1 and (merged >= MERGE_EVERY or
                                        len(pend) <= QUEUE_PARALLEL):
            try:
                ingest.merge_bags(pending_merge, store.DATA_DIR)
            except Exception as e:
                print("[BULKBAGS] merge failed: %s" % e, flush=True)
            pending_merge = {}
            merged = 0
            try:
                store.clear_cache()
            except Exception:
                pass
        if progress:
            progress(st["done"], st.get("total") or 0, "bag records")
        print("[BULKBAGS] bags %s/%s (found %s, missing %s)"
              % (st["done"], st.get("total"), st.get("found"),
                 st.get("missing")), flush=True)
        # ── fatal error (VPN off / relay down) → job pause ─────────────
        if fatal is not None:
            st["status"] = "paused"
            st["phase"] = "paused"
            if fatal.error == "VPN_OFF":
                st["error"] = ("the VPN laptop cannot reach the TMS (VPN OFF) - "
                               "the bulk bag search is paused and your bag list "
                               "is safe.")
            else:
                st["error"] = ("the relay / TMS did not answer (%s) - the bulk "
                               "bag search is paused and your bag list is safe."
                               % (fatal.error or fatal.code))
            _write_state(st)
            print("[BULKBAGS] paused - %s" % st["error"], flush=True)
            return

    if pending_merge:
        try:
            ingest.merge_bags(pending_merge, store.DATA_DIR)
        except Exception:
            pass
        try:
            store.clear_cache()
        except Exception:
            pass
    st["queue"] = queue
    st["phase"] = "follow"
    _write_state(st)


def _transient_error(err):
    """Ye error TRANSIENT hai? (worker abhi bhi online hai to retry)

    VPN tunnel ka 1-second hiccup (502) ya relay ka ek timeout - is se
    poori job pause nahi honi chahiye. Worker ka heartbeat fresh hai to
    iska matlab laptop online hai - chunk ko dobara try karo.
    """
    code = int(getattr(err, "code", 0) or 0)
    ecode = str(getattr(err, "error", "") or "")
    if code != 502 and "VPN" not in ecode.upper() and "TIMEOUT" not in ecode.upper():
        return False
    try:
        w = tms.worker_online()
    except Exception:
        return False
    return bool(w.get("ok"))


def _run_chunks(batch, source, fetch, sizes, known_missing, on_chunk=None):
    """Queue ke chunks ko parallel chalao.

    `fetch` = tms.bag_multi_track / tms.multi_track (missing + partial
    sets ko in-place update karta hai - wapas yahi set padha jata hai).

    `on_chunk` = optional callback (chunk, records, missing, partial,
    stats) - jab ek chunk khatam ho turant call hota hai (live progress).
    Ye MAIN thread me chalta hai (as_completed loop) - koi race nahi.

    Returns (results, fatal_error, transient):
      results   = [(chunk, records, missing, partial, stats), ...]
      fatal     = pehla fatal error (VPN off / relay down) - None agar sab
                  theek chala
      transient = kitne chunks sirf TRANSIENT error se fail hue (worker
                  online hai -> unhe chunk retry karna hai, job rukega nahi)
    ⚠️ Ek chunk fail hone par BAaki chunks ka data ZAYA nahi jata - jo
       chunks success hue unka data turant save hota hai.
    """
    from concurrent.futures import as_completed
    from core.pool import get_pool
    out = []
    fatal = None
    workers = min(QUEUE_PARALLEL, len(batch))
    ex = get_pool("bulkbags", max(QUEUE_PARALLEL, 2))

    def _run_one(c):
        """Ek queue item ko chalao.

        Returns: (c, ids, miss_set, part_set, stats, recs) - 6 values
        (sequential fallback path me unpack hota hai - 5 hone par
        ValueError aata tha).
        """
        ids = _item_ids(c, source)
        # ⚠️ 06-Dec: CONFIRMED-missing IDs dobara TMS ko mat bhejo.
        if known_missing:
            ids = [i for i in ids if i not in known_missing]
        if not ids:
            c["state"] = "done"
            c["found"] = 0
            c["missing"] = 0
            return c, [], set(), set(), {}, {}
        size = _size_for(c, sizes)
        miss_set = set(known_missing)
        part_set = set()
        st_chunk = {}
        recs = fetch(ids, chunk=size, missing=miss_set, partial=part_set,
                     stats=st_chunk)
        return c, ids, miss_set, part_set, st_chunk, recs

    futs = {}
    transient = 0
    try:
        for c in batch:
            ids = _item_ids(c, source)
            # ⚠️ 06-Dec: known-missing skip (0 TMS calls)
            if known_missing:
                ids = [i for i in ids if i not in known_missing]
            if not ids:
                c["state"] = "done"
                c["found"] = 0
                c["missing"] = 0
                continue
            size = _size_for(c, sizes)
            miss_set = set(known_missing)
            part_set = set()
            st_chunk = {}
            futs[ex.submit(fetch, ids, chunk=size,
                           missing=miss_set, partial=part_set,
                           stats=st_chunk)] = (
                c, ids, miss_set, part_set, st_chunk)
    except RuntimeError:
        # Hostinger thread limit - sequential chalao (data safe)
        futs = {}
        for c in batch:
            try:
                c2, ids, miss_set, part_set, st_chunk, recs = _run_one(c)
            except tms.TmsSearchError as e:
                fatal = fatal or e
                c["tries"] = c.get("tries", 0) + 1
                continue
            except Exception:
                continue
            c["state"] = "done"
            c["found"] = len(recs or {})
            c["missing"] = len(miss_set)
            recs = recs or {}
            new_miss = miss_set - set(known_missing)
            new_part = part_set - set(recs.keys()) - new_miss
            if on_chunk is not None:
                try:
                    on_chunk(c, recs, new_miss, new_part, st_chunk)
                except Exception as e:
                    print("[BULKBAGS] chunk apply failed: %s" % e, flush=True)
            out.append((c, recs, new_miss, new_part, st_chunk))
        return out, fatal, transient
    for f in as_completed(futs):
        c, ids, miss_set, part_set, st_chunk = futs[f]
        try:
            recs = f.result() or {}
        except tms.TmsSearchError as e:
            # VPN off / relay down - chunk pending rahega (retry hoga)
            c["tries"] = c.get("tries", 0) + 1
            # ⚠️ Ek TRANSIENT 502 (VPN tunnel ka 1-second hiccup) poore
            #    batch ko rok deta tha - 5 min wait + auto-resume. Ab agar
            #    worker abhi bhi ONLINE hai to ye chunk retry hoga, job
            #    rukega nahi (data safe rahega).
            if _transient_error(e):
                transient += 1
                continue
            fatal = fatal or e
            continue
        except Exception as e:
            # Non-TmsSearchError exception (programming error, etc.) -
            # do NOT silently swallow; mark chunk as failed so it can be
            # retried, and log the error for debugging.
            print("[BULKBAGS] chunk %s unexpected error: %s" % (c.get("id"), e), flush=True)
            c["tries"] = c.get("tries", 0) + 1
            c["error"] = "%s: %s" % (type(e).__name__, e)
            # Don't set recs = {} - leave chunk in pending/retry state
            continue
        new_miss = miss_set - set(known_missing)
        # partial = jinke liye TMS ne data nahi diya (confirm bhi nahi)
        new_part = part_set - set(recs.keys()) - new_miss
        if on_chunk is not None:
            # ⚠️ Chunk turant apply - progress har chunk ke baad dikhta hai
            #    (pehle poora batch wait karna padta tha = 10-15 min gap)
            try:
                on_chunk(c, recs, new_miss, new_part, st_chunk)
            except Exception as e:
                print("[BULKBAGS] chunk apply failed: %s" % e, flush=True)
        out.append((c, recs, new_miss, new_part, st_chunk))
    return out, fatal, transient


def _shipment_ids_of(bag_ids):
    """Fallback - in bags ke shipment IDs (purane data se)."""
    try:
        bags_data, index = store.bag_dataset()
    except Exception:
        return []
    want = set(str(b).upper() for b in (bag_ids or []))
    out = []
    seen = set()
    for b in bags_data:
        bid = str(b.get("bag_tracking_id") or b.get("bag_id") or "").upper()
        if want and bid not in want:
            continue
        for sid in bagdata.shipment_ids(b):
            key = str(sid).strip().upper()
            if key and key not in seen:
                seen.add(key)
                out.append(sid)
    if not want:
        for sid in (index or {}):
            if sid not in seen:
                seen.add(sid)
                out.append(sid)
    return store.filter_visible_ids(out)


def _phase_shipments(st, progress):
    """Us bags ke SAARE shipments -> All Shipments (QUEUE se)."""
    st["phase"] = "follow"
    _write_state(st)
    ids = _read_lines(SHIPMENTS_FILE)
    if not ids:
        # fallback - found bags se nikaalo
        ids = _shipment_ids_of(_read_lines(FOUND_FILE))
        if ids:
            _write_lines(SHIPMENTS_FILE, ids)
    # unique, order me
    seen = set()
    uniq = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    ids = uniq
    # Full exclusion policy BEFORE queue construction.  Excluded IDs are
    # removed from both the normal candidate list and the ledger-absent
    # retry list below.
    before_exclusion = len(ids)
    ids = store.filter_visible_ids(ids)
    st["ship_excluded"] = max(0, before_exclusion - len(ids))
    # ⚠️ 06-Dec: pehle se check ho chuke shipments SKIP (daily run me
    #    har din purani list dobara TMS pe jaati thi - 315K calls/day
    #    ka pure waste). Ab ledger se sirf wo IDs skip hote hain jinke
    #    ACTUAL shipment rows SQLite store me hain. Ledger me ID hone par
    #    bhi row missing ho to use dobara fetch karna hai.
    ship_done = set(_read_lines(SHIPMENTS_DONE_FILE))
    done_new = set()
    stored_done = set()
    stored_norm = set()
    ledger_absent = set()
    if ship_done:
        try:
            stored_done = set(sq.shipment_ids_in_ci(ship_done))
            stored_norm = {str(x).strip().upper() for x in stored_done}
        except Exception:
            stored_done = set()
            stored_norm = set()
        ledger_absent = {sid for sid in ship_done
                         if str(sid).strip().upper() not in stored_norm
                         and not store.is_shipment_excluded(sid)}

    # Purane ledger ke missing IDs bhi current list me nahi ho sakte -
    # unhe explicitly candidate list me wapas add karo.
    for sid in sorted(ledger_absent):
        if sid not in seen:
            seen.add(sid)
            ids.append(sid)

    before = len(ids)
    ids = [i for i in ids
           if str(i).strip().upper() not in stored_norm]
    st["ship_skipped_done"] = before - len(ids)
    st["ship_refetch_absent"] = len(ledger_absent)
    st["ship_total"] = len(ids)
    queue = st.get("ship_queue") or []
    # Resume-safe: a queue persisted before an exclusion rule changed may
    # still contain now-hidden IDs.  Scrub it before any chunk is executed.
    for _c in queue:
        _ids = list(_c.get("ids") or [])
        _keep = store.filter_visible_ids(_ids)
        if len(_keep) != len(_ids):
            _c["ids"] = _keep
            _c["state"] = "pending" if _keep else "done"
            _c["found"] = 0
            _c["missing"] = 0
    if not queue:
        # ⚠️ Explicit IDs rakhna zaroori hai (range nahi) - app restart
        #    ke baad `ids` list badal sakti hai (ship_done ledger bharne
        #    se filtered hoti hai) -> range shift se GALAT IDs check hote.
        queue = []
        for i in range(0, len(ids), SHIP_CHUNK):
            queue.append({"ids": ids[i:i + SHIP_CHUNK], "step": 0,
                          "tries": 0, "state": "pending", "found": 0,
                          "missing": 0})
        st["ship_queue"] = queue
        _write_state(st)
    elif ledger_absent:
        # Resume-safe: stale ledger ID purane DONE chunk me pada ho to
        # pending retry chunk append karo. Pending chunk me already hai
        # to duplicate nahi banega.
        pending_ids = set()
        for c in queue:
            if (c.get("state") or "pending") == "pending":
                pending_ids.update(c.get("ids") or [])
        retry_ids = [i for i in sorted(ledger_absent)
                     if i not in pending_ids]
        for i in range(0, len(retry_ids), SHIP_CHUNK):
            queue.append({"ids": retry_ids[i:i + SHIP_CHUNK], "step": 0,
                          "tries": 0, "state": "pending", "found": 0,
                          "missing": 0})
        st["ship_queue"] = queue
        _write_state(st)
    # Do NOT use ``bulk_bags_missing.txt`` here: it contains missing BAG IDs,
    # not missing shipment IDs. Shipment IDs confirmed missing in an older
    # run are still re-fetched when no actual shipment row exists, per the
    # ledger rule.
    known_missing = set()
    while True:
        if _cancel.is_set():
            return
        pend = [c for c in queue if (c.get("state") or "pending") == "pending"]
        if not pend:
            break
        if not _worker_check(st):
            return
        batch = pend[:QUEUE_PARALLEL]

        def _apply(c, recs, miss, part, stats):
            """Apply one shipment chunk durably.

            A chunk is marked done only AFTER its shipment records have
            been committed to SQLite. If the merge fails, the chunk stays
            pending and is fetched again; the done ledger is never advanced
            ahead of the actual shipment rows.
            """
            recs = recs or {}
            miss = set(miss or set())

            merge_error = None
            if recs:
                try:
                    ingest.merge_shipments(recs, store.DATA_DIR)
                    try:
                        store.clear_cache()
                    except Exception:
                        pass
                except Exception as e:
                    merge_error = e

            st["calls"] = (st.get("calls") or 0) + int(stats.get("calls") or 0)
            st["split"] = (st.get("split") or 0) + int(stats.get("split") or 0)

            if merge_error is not None:
                c["state"] = "pending"
                c["tries"] = c.get("tries", 0) + 1
                st["ship_merge_error"] = ("%s: %s" %
                                          (type(merge_error).__name__,
                                           str(merge_error)[:160]))
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("shipment data could not be saved - the "
                               "search is paused and this chunk will be "
                               "retried after the data store recovers")
                st["ship_queue"] = queue
                st["updated"] = _stamp()
                _write_state(st)
                print("[BULKBAGS] shipment merge failed - chunk stays "
                      "pending: %s" % st["ship_merge_error"], flush=True)
                return

            c["found"] = len(recs)
            c["missing"] = len(miss)
            if recs:
                st["ship_found"] = (st.get("ship_found") or 0) + len(recs)
            if miss:
                st["ship_missing"] = (st.get("ship_missing") or 0) + len(miss)
                _append_lines(SHIPMENTS_MISSING_FILE, sorted(miss))

            # Only resolved IDs enter the done ledger. PARTIAL leftovers
            # remain pending work and must not be recorded as resolved.
            cids = set(recs.keys()) | miss
            if cids:
                done_new.update(cids)

            if part:
                # Partial data - retry the leftovers in smaller chunks.
                step = int(c.get("step") or 0)
                nxt = step + 1
                if nxt < len(SHIP_SIZES):
                    size = SHIP_SIZES[nxt]
                    pl = sorted(part)
                    for i in range(0, len(pl), size):
                        queue.append({"ids": pl[i:i + size], "step": nxt,
                                      "state": "pending", "found": 0,
                                      "missing": 0, "tries": 0})
                    c["state"] = "done"
                else:
                    c["state"] = "pending"
                    c["tries"] = c.get("tries", 0) + 1
            else:
                c["state"] = "done"

            st["ship_queue"] = queue
            st["ship_done"] = min(
                int(st.get("ship_total") or 0),
                int(st.get("ship_found") or 0) +
                int(st.get("ship_missing") or 0))
            st["updated"] = _stamp()
            _write_state(st)
            if progress:
                progress(st["ship_done"], st.get("ship_total") or 0,
                         "shipments")

        results, fatal, transient = _run_chunks(
            batch, ids, partial(tms.multi_track, owner=LANE,
                                stop_check=_cancel.is_set),
            SHIP_SIZES, known_missing, on_chunk=_apply)
        if st.get("status") == "paused":
            _write_state(st)
            return
        if transient and not results:
            st["err_rounds"] = int(st.get("err_rounds") or 0) + 1
            if st["err_rounds"] > MAX_TRIES:
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = ("the relay / TMS did not answer - the bulk bag "
                               "search is paused and your bag list is safe.")
                _write_state(st)
                print("[BULKBAGS] paused - %s" % st["error"], flush=True)
                return
            print("[BULKBAGS] transient relay error (round %d) - retrying"
                  % st["err_rounds"], flush=True)
            time.sleep(15)
        else:
            st["err_rounds"] = 0
        # (chunk results already apply ho chuke hain - on_chunk me)
        st["ship_queue"] = queue
        st["ship_done"] = min(
            int(st.get("ship_total") or 0),
            int(st.get("ship_found") or 0) +
            int(st.get("ship_missing") or 0))
        if not st.get("admin_stopped"):
            st["error"] = ""
        _write_state(st)
        if progress:
            progress(st["ship_done"], st.get("ship_total") or 0, "shipments")
        print("[BULKBAGS] shipments %s/%s"
              % (st["ship_done"], st.get("ship_total")), flush=True)
        # ── done-ledger flush (har 25 chunk) ────────────────────────────
        #    Dedupe rakhte hain - file roz 315K lines bhar jaati.
        if done_new:
            try:
                _write_lines(SHIPMENTS_DONE_FILE,
                             sorted(ship_done | done_new))
            except Exception:
                pass
        if fatal is not None:
            st["status"] = "paused"
            st["phase"] = "paused"
            st["error"] = ("the relay / TMS did not answer (%s) - paused, "
                           "your data is safe."
                           % (fatal.error or fatal.code))
            _write_state(st)
            return
    # ── done-ledger FINAL flush ──────────────────────────────────────────
    if done_new:
        try:
            _write_lines(SHIPMENTS_DONE_FILE, sorted(ship_done | done_new))
        except Exception:
            pass
    try:
        store.clear_cache()
    except Exception:
        pass
    st["phase"] = "done" if not st.get("with_detail") else "detail"
    _write_state(st)


def _phase_detail(st, progress):
    """Optional phase - customer contact (PII), bahut slow.

    ⚠️ 06-Dec speed fix: pehle har ID ke liye alag thread + alag relay
       push + alag polling loop (6 threads) = ~2.5 IDs/s. Ab batched
       wave: `tms.detail_many` ek push + ek fetch me 24 IDs laata hai
       (worker 32 threads me parallel execute karta hai).
    """
    ids = _read_lines(SHIPMENTS_FILE)
    if not ids:
        st["phase"] = "done"
        _write_state(st)
        return
    # ⚠️ EXCLUSION FIRST - detail (PII) queue bhi excluded IDs nahi
    #    mangni chahiye. SHIPMENTS_FILE purane run ka ho sakta hai.
    _vis = store.filter_visible_ids(ids)
    if len(_vis) != len(ids):
        st["detail_excluded"] = (st.get("detail_excluded") or 0) + \
            (len(ids) - len(_vis))
        ids = _vis
    if not ids:
        st["phase"] = "done"
        _write_state(st)
        return
    st["phase"] = "detail"
    _write_state(st)
    batch = []
    done = int(st.get("detail_done") or 0)
    errors = int(st.get("errors") or 0)
    todo = ids[done:]
    st["detail_pending"] = len(todo)
    _write_state(st)
    wave = max(1, min(int(DETAIL_WAVE or 24), 60))

    def flush(force=False):
        nonlocal batch
        if batch and (force or len(batch) >= DETAIL_BATCH):
            try:
                ingest.merge_details(dict(batch), compact=True)
            except Exception:
                pass
            batch = []

    for w0 in range(0, len(todo), wave):
        if _cancel.is_set():
            break
        grp = todo[w0:w0 + wave]
        try:
            res = tms.detail_many(grp, timeout=DETAIL_TIMEOUT, owner=LANE,
                                  stop_check=_cancel.is_set, wave=wave)
        except Exception as e:
            res = [(sid, {"_error": "%s: %s" % (type(e).__name__, e)}, 0)
                   for sid in grp]
        for sid, dt, _secs in res:
            dt = dt or {}
            if dt and not dt.get("_error"):
                batch.append({sid: dt})
            else:
                errors += 1
            done += 1
        flush()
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


# ── DAILY AUTO RUN (06-Dec) ────────────────────────────────────────────────
def set_daily_paused(paused=True):
    """Daily auto-run pause / resume karo (admin toggle).

    Paused = file exists. Isse bench / manual test me auto-run nahi
    chalta, aur user ko bhi control milta hai.
    """
    try:
        if paused:
            _write_lines(DAILY_PAUSE_FILE, ["paused"])
        else:
            try:
                os.remove(DAILY_PAUSE_FILE)
            except Exception:
                pass
    except Exception:
        pass
    return {"ok": True, "paused": bool(paused)}


def daily_paused():
    """Daily auto-run paused hai?"""
    return os.path.exists(DAILY_PAUSE_FILE)


def set_master_list(bag_ids):
    """Master list set karo (roz 5000 bag IDs isme se nikalenge).

    Returns: {"ok": True, "count": N, "pending": M}
    """
    bags = parse_bags(bag_ids)
    if not bags:
        return {"ok": False, "error": "No bag IDs found in the list"}
    _write_lines(MASTER_FILE, bags)
    done = set(_read_lines(FOUND_FILE)) | set(_read_lines(MISSING_FILE))
    todo = [b for b in bags if b not in done]
    return {"ok": True, "count": len(bags), "pending": len(todo),
            "daily": DAILY_BAGS}


def master_status():
    """Master list ka status (kitne bache, agla run kab hai)."""
    bags = _read_lines(MASTER_FILE)
    done = set(_read_lines(FOUND_FILE)) | set(_read_lines(MISSING_FILE))
    todo = [b for b in bags if b not in done]
    ds = _read_json(DAILY_STATE, {})
    st = _read_state()
    return {"ok": True, "master": len(bags), "done": len(bags) - len(todo),
            "pending": len(todo), "daily": DAILY_BAGS,
            "hour": DAILY_HOUR, "last_run": ds.get("last_day") or "",
            "last_taken": ds.get("taken") or 0,
            "paused": daily_paused(),
            "job_status": st.get("status") or "idle",
            "job_running": _run_lock.locked()}


def daily_tick(now=None, force=False):
    """Roz ka auto-run (agar is time par list bachi hai to chala do).

    Manual trigger bhi yahi se hota hai (force=True) - force se "aaj
    already chala" wali check aur DAILY_HOUR check skip ho jate hain
    (admin "abhi chala do" dabaye to turant start hona chahiye).
    """
    now = float(now or time.time())
    lt = time.localtime(now)
    # ⚠️ (09-Dec) BUG FIX: `day` key server-LOCAL (UTC) time se banti thi.
    #    Server TZ = UTC hai, team IST me kaam karti hai -> raat 00:00-05:30
    #    IST me "aaj" ka run agle UTC din ke "last_day" me likha jata tha
    #    -> admin "Run now" (force=True) dabane par SAME IST din me do baar
    #    run ho jata tha (double bag pulls = double TMS load).
    #    Ab `day` = IST calendar day (core/isttime.py single source).
    #    NOTE: `lt.tm_hour` (DAILY_HOUR check) jaan-boojh kar UTC rahega
    #    - DAILY_HOUR=4 UTC = 09:30 IST (scheduler UTC par design hai).
    day = isttime.today()
    ds = _read_json(DAILY_STATE, {})
    if not force and daily_paused():
        return {"ok": True, "skipped": True, "reason": "daily auto-run is paused"}
    # ⚠️ (08-Dec) admin ne "Stop queue" dabaya hai to daily auto-run bhi
    #    NAHI chala - jab tak admin khud Resume na kare (durable flag).
    #    force=True (admin ka "Run now" button) flag ko override karta hai.
    if not force:
        try:
            from core import flags
            if flags.is_set(FLAG):
                return {"ok": True, "skipped": True,
                        "reason": "the bulk-bags queue is stopped by the admin"}
        except Exception:
            pass
    if not force and ds.get("last_day") == day:
        return {"ok": True, "skipped": True, "reason": "already ran today"}
    if not force and DAILY_HOUR and lt.tm_hour < DAILY_HOUR:
        return {"ok": True, "skipped": True, "reason": "not the scheduled hour",
                "hour": DAILY_HOUR, "now": lt.tm_hour}
    master = _read_lines(MASTER_FILE)
    if not master:
        return {"ok": True, "skipped": True, "reason": "no master list"}
    done = set(_read_lines(FOUND_FILE)) | set(_read_lines(MISSING_FILE))
    todo = [b for b in master if b not in done]
    if not todo:
        _write_json(DAILY_STATE, {"last_day": day, "at": _stamp(), "taken": 0})
        return {"ok": True, "skipped": True, "reason": "master list complete"}
    # already koi job chal rahi hai? - chhedte nahi
    st = _read_state()
    err = str(st.get("error") or "")
    if (st.get("status") in ("running", "paused")
            and not st.get("admin_stopped")
            and "cancelled by admin" not in err
            and "stopped by the admin" not in err):
        return {"ok": True, "skipped": True, "reason": "a job is already active"}
    # worker (VPN laptop) online nahi to queue me maar ke nahi rakhenge
    try:
        w = tms.worker_online()
        if not w.get("ok"):
            return {"ok": True, "skipped": True,
                    "reason": "VPN worker offline: %s" % (w.get("reason") or "")}
    except Exception:
        pass
    take = todo[:DAILY_BAGS]
    r = _start(take, with_shipments=True, with_detail=False,
               continue_results=True)
    _write_json(DAILY_STATE, {"last_day": day, "at": _stamp(),
                               "taken": len(take), "left": len(todo) - len(take),
                               "job_id": r.get("job_id")})
    print("[BULKBAGS-DAILY] %s: %d bag IDs start (left %d)"
          % (day, len(take), len(todo) - len(take)), flush=True)
    return {"ok": True, "started": True, "taken": len(take),
            "left": len(todo) - len(take), "job_id": r.get("job_id")}


def daily_scheduler_thread():
    """Background thread - roz DAILY_HOUR par 5000 bags chalao."""
    while True:
        time.sleep(180)
        try:
            daily_tick()
        except Exception as e:
            print("[BULKBAGS-DAILY] %s: %s" % (type(e).__name__, e), flush=True)


# ── boot resume ──────────────────────────────────────────────────────────
def resume_if_needed():
    """App boot par chal raha bulk bag job resume karo.

    ⚠️ admin ne Stop dabaya hai to job BILKUL restart nahi hona chahiye
       (durable `admin_stopped` flag check karo - `error` field kisi
       phase me wipe ho jata hai, isliye wo reliable nahi hai).
    """
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "bags": status()}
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
    if st.get("status") == "paused":
        try:
            r = tms.relay("ping", timeout=25)
            if not (r or {}).get("ok"):
                print("[BULKBAGS] relay down - resume nahi kiya", flush=True)
                return {"ok": True, "skipped": True, "relay": "down"}
        except Exception:
            return {"ok": True, "skipped": True, "relay": "down"}
        # ⚠️ (12-Dec round-27) VPN WORKER offline hai to NAYA job mat banao.
        #    Pehle har 5-min cycle par `resume()` chalta tha -> naya
        #    job_id + naya thread + 1375-ID ka recheck round RESTART
        #    (job list spam, zyada load, aur worker wapas aane par
        #    turant dobara poora round chalta). Ab worker check pehle.
        try:
            w = tms.worker_online()
        except Exception:
            w = {}
        if not (w or {}).get("ok"):
            print("[BULKBAGS] VPN worker offline - resume nahi kiya", flush=True)
            return {"ok": True, "skipped": True, "worker": "offline"}
    return resume()
