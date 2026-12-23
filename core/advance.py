"""AUTOMATIC ADVANCE FILTER - the daily 5-minute routine.

One click se poora kaam:

    bag IDs
      -> tracking IDs            (TMS bag multi-track, ya local store se)
      -> prefix exclusion        (global 4th-char rule + module prefixes)
      -> bulk search (multi-track)
      -> PERMANENT data asset    (private/advance/assets/<run>.json)
      -> pincode-wise filter     == THE MAIN WORKING DATA
                                 (pincodes = delivery boy areas ka union)
      -> single search           (full customer record for working rows)
      -> delivery-boy assignment (pincode-wise) + EQUAL call distribution
      -> telecaller bridge number (har telecaller ke apne calls ka)
      -> delivery-boy bridge number (har delivery boy ke route ka)

Serve pincodes alag list se nahi aate - **delivery boy areas** (core/
dpareas.py) se aate hain. Area ka order = route order = calling order
(drag & drop se set hota hai).

Storage (PRIVATE - gitignored, public repo safe):
    advance.json              config + run history
    advance/assets/<id>.json  permanent bulk-search data asset
    bridge_sides.json         bridge number per side (tc / dp)

Public repo me koi customer PII nahi - sab private folder me hai.
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

try:
    from core import bridgevalid, dpareas, ingest, jobs, leads, ops, paths, store, tms
    from core import isttime
except ImportError:                     # direct module import
    from . import dpareas, ingest, jobs, leads, ops, paths, store, tms  # type: ignore
    from . import bridgevalid  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
ADVANCE_DIR = os.path.join(PRIVATE_DIR, "advance")
ASSET_DIR = os.path.join(ADVANCE_DIR, "assets")
WORK_DIR = os.path.join(ADVANCE_DIR, "work")
STATE_FILE = os.path.join(PRIVATE_DIR, "advance.json")
BRIDGE_FILE = os.path.join(PRIVATE_DIR, "bridge_sides.json")

SIDES = ("tc", "dp")

DEFAULT_CONFIG = {
    # module level prefix exclusion (global rule ke upar)
    "exclude_prefixes": [],
    # serve pincodes - sirf tab use hote hain jab delivery-boy areas
    # define nahi hue (areas = primary source, see core/dpareas.py)
    "pincodes": [],
    "use_pincode_filter": True,
    # pincode se DP auto assign
    "auto_dp": True,
    # bridge numbers
    "bridge_tc": True,
    "bridge_dp": True,
    # single search for the working rows
    "single_search": True,
    "single_limit": 2000,
    # bulk search chunk (multi-track)
    "chunk": 1000,
    # parallel detail workers for the single search
    "workers": 6,
}

_lock = threading.RLock()
_run_lock = threading.Lock()


# ── file helpers ─────────────────────────────────────────────────────────
def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data, compact=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _stamp():
    # ⚠️ (09-Dec) IST - assignment "at" values ke saath match hoti hain.
    return isttime.stamp()


def _norm_mobile(m):
    d = re.sub(r"\D", "", str(m or ""))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    return d


# ── CONFIG ───────────────────────────────────────────────────────────────
def config():
    """Current config (defaults + saved)."""
    d = _read(STATE_FILE, {}) or {}
    cfg = dict(DEFAULT_CONFIG)
    saved = d.get("config") or {}
    for k, v in saved.items():
        if k in cfg:
            cfg[k] = v
    cfg["pincodes"] = [str(p).strip() for p in (cfg.get("pincodes") or [])
                       if str(p).strip()]
    cfg["exclude_prefixes"] = [str(p).strip().upper()
                               for p in (cfg.get("exclude_prefixes") or [])
                               if str(p).strip()]
    return cfg


def save_config(patch):
    """Config update (sirf known keys)."""
    with _lock:
        d = _read(STATE_FILE, {}) or {}
        cfg = dict(d.get("config") or {})
        for k, v in (patch or {}).items():
            if k not in DEFAULT_CONFIG:
                continue
            if k in ("pincodes", "exclude_prefixes"):
                if isinstance(v, str):
                    v = re.split(r"[\s,;]+", v)
                v = [str(x).strip() for x in (v or []) if str(x).strip()]
                if k == "exclude_prefixes":
                    v = [x.upper() for x in v]
            elif k in ("use_pincode_filter", "auto_dp", "bridge_tc",
                       "bridge_dp", "single_search"):
                v = bool(v)
            elif k in ("single_limit", "chunk", "workers"):
                try:
                    v = max(1, int(v))
                except Exception:
                    continue
            cfg[k] = v
        d["config"] = cfg
        d["updated"] = _stamp()
        _write(STATE_FILE, d)
    return config()


# ── RUNS ─────────────────────────────────────────────────────────────────
def runs():
    d = _read(STATE_FILE, {}) or {}
    r = d.get("runs") or {}
    return r if isinstance(r, dict) else {}


def save_runs(runs_map):
    with _lock:
        d = _read(STATE_FILE, {}) or {}
        d["runs"] = runs_map or {}
        d["updated"] = _stamp()
        _write(STATE_FILE, d)


def update_run(run_id, **fields):
    # run_id blank hai (delivery hook background me chalta hai) to koi
    # run record nahi banega - warna history me ek khali entry aa jayegi.
    if not run_id:
        return {}
    with _lock:
        rs = runs()
        rec = rs.get(run_id) or {}
        rec.update(fields)
        rec["updated"] = _stamp()
        rs[run_id] = rec
        save_runs(rs)
        return rec


def run_info(run_id):
    return runs().get(run_id) or {}


def run_list(limit=25):
    rs = runs()
    out = []
    for rid, rec in sorted(rs.items(),
                           key=lambda kv: -(kv[1].get("created_ts") or 0)):
        out.append({
            "id": rid,
            "created": rec.get("created"),
            "status": rec.get("status"),
            "phase": rec.get("phase"),
            "step": rec.get("step"),
            "bags": rec.get("bags_total"),
            "tracking_ids": rec.get("tracking_ids"),
            "excluded": rec.get("excluded"),
            "found": rec.get("found"),
            "working": rec.get("working_count"),
            "assigned": rec.get("assigned"),
            "bridge_tc": rec.get("bridge_tc"),
            "bridge_dp": rec.get("bridge_dp"),
            "error": rec.get("error") or "",
        })
    return out[:limit]


def _log(run_id, msg):
    if not run_id:
        print("[ADVANCE] %s" % msg, flush=True)
        return
    with _lock:
        rec = update_run(run_id)
        log = list(rec.get("log") or [])
        log.append("%s  %s" % (_stamp(), msg))
        rec["log"] = log[-80:]
        rs = runs()
        rs[run_id] = rec
        save_runs(rs)
    print("[ADVANCE] %s" % msg, flush=True)


# ── ASSET (permanent bulk-search data) ───────────────────────────────────
_SAFE_RID_RX = re.compile(r"[^A-Za-z0-9_.\-]")


def safe_run_id(run_id):
    """run_id ko file-name safe banao (path traversal block).

    ⚠️ (13-Dec round-30) BUG FIX: `/api/advance/asset/<run_id>` route ne
    raw run_id ko filename me joda tha - URL me `..%2F` bhejne par
    ASSET_DIR ke BAHAR ke files padhe ja sakte the (authenticated admin
    hi ho, par codebase ke baaki sab download endpoints sanitise karte
    hain - export_job.file_path(), appupdate.download_path()). Legit
    run ids `adv_YYYYMMDD_HHMMSS_xxxx` hain - sanitise par waise hi
    rehte hain. (Content-Disposition header injection bhi block - run_id
    me newline/quote jana band.)
    """
    return _SAFE_RID_RX.sub("", str(run_id or "")).strip(".")[:120]


def asset_path(run_id):
    return os.path.join(ASSET_DIR, "%s.json" % safe_run_id(run_id))


def asset_dir(run_id):
    """Bade run ke liye records ke part files (RAM me na aayein)."""
    return os.path.join(ASSET_DIR, "%s.d" % safe_run_id(run_id))


def save_asset(run_id, payload):
    os.makedirs(ASSET_DIR, exist_ok=True)
    _write(asset_path(run_id), payload, compact=True)
    return asset_path(run_id)


def save_asset_part(run_id, idx, recs):
    """Ek bulk-search chunk ka record part file me (resume ke liye)."""
    d = asset_dir(run_id)
    os.makedirs(d, exist_ok=True)
    _write(os.path.join(d, "rec_%05d.json" % int(idx)), recs or {},
           compact=True)
    return d


def save_asset_manifest(run_id, payload):
    """Chunked asset ka manifest (records part files me rehte hain)."""
    payload = dict(payload or {})
    payload["chunked"] = True
    payload.setdefault("records", {})
    payload["records_file"] = asset_dir(run_id)
    return save_asset(run_id, payload)


def asset_records(run_id):
    """Saare parts merge karke records (chhoti run - manifest se)."""
    asset = load_asset(run_id) or {}
    if not asset.get("chunked"):
        return asset.get("records") or {}
    out = {}
    d = asset.get("records_file") or asset_dir(run_id)
    try:
        names = sorted(os.listdir(d))
    except Exception:
        return {}
    for n in names:
        if not n.startswith("rec_"):
            continue
        part = _read(os.path.join(d, n), {}) or {}
        out.update(part)
    return out


def load_asset(run_id):
    return _read(asset_path(run_id), {}) or {}


def asset_exists(run_id):
    return os.path.exists(asset_path(run_id))


# ── WORK / CHECKPOINT (bade run ka resume) ───────────────────────────────
def work_path(run_id):
    return os.path.join(WORK_DIR, "%s.json" % run_id)


def load_work(run_id):
    """Checkpoint - private/advance/work/<run_id>.json"""
    return _read(work_path(run_id), {}) or {}


def save_work(run_id, data):
    os.makedirs(WORK_DIR, exist_ok=True)
    _write(work_path(run_id), data or {}, compact=True)
    return work_path(run_id)


def clear_work(run_id):
    try:
        p = work_path(run_id)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass


# ── BAG LIST FILE (bade list run record me nahi - JSON chhota rahe) ──────
BAGS_INLINE_MAX = 500


def bags_file_path(run_id):
    return os.path.join(WORK_DIR, "%s_bags.txt" % run_id)


def write_bags_file(run_id, bags):
    os.makedirs(WORK_DIR, exist_ok=True)
    with open(bags_file_path(run_id), "w", encoding="utf-8") as f:
        f.write("\n".join(str(b) for b in (bags or [])))
    return bags_file_path(run_id)


def read_bags_file(run_id):
    try:
        with open(bags_file_path(run_id), encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip()]
    except Exception:
        return []


# ── BRIDGE SIDES (telecaller / delivery boy) ─────────────────────────────
# ⚠️ BRIDGE = DAY-SCOPED (06-Dec user rule)
#   "raat ke 12 baje hi bridge number and PIN kaam nahi krega - jo aaj
#    banaya hai wo next day ke liye"
#   Matlab: bridge number + PIN SIRF us din ka hai. Raat 12 baje (00:00
#   IST) expire ho jata hai - next day ke liye naya banana padta hai.
#   Is liye har record me "date" (IST date) store hota hai aur read-time
#   par check hota hai (expired record "" return karta hai - koi stale
#   number kabhi dial nahi hoga).
#
#   Day boundary IST hai (server UTC hai - 18:30 UTC = 00:00 IST).
#   Validity is intentionally NOT configurable: stale/future records and
#   ``EKART_BRIDGE_VALID_DAYS`` extensions must never remain usable.
BRIDGE_VALID_DAYS = 0
BRIDGE_TZ = timezone(timedelta(hours=5, minutes=30))   # IST (no tzdata needed)


def _ist_now():
    return datetime.now(BRIDGE_TZ)


def _today():
    """Aaj ki date - IST (canonical source)."""
    return bridgevalid.today()


def bridge_sides():
    return _read(BRIDGE_FILE, {}) or {}


def _bridge_expired(rec):
    """True unless the record belongs exactly to the current IST day."""
    return bool(bridgevalid.active(rec).get("expired"))


def set_bridge(side, mobile, rec):
    """Bridge number store (side = tc | dp)."""
    side = side if side in SIDES else "tc"
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "mobile number required"}
    with _lock:
        d = bridge_sides()
        d.setdefault(side, {})
        d[side][mob] = {"bridge": (rec or {}).get("bridge") or "",
                        "pin": (rec or {}).get("pin") or "",
                        "source": (rec or {}).get("source") or "",
                        # ⚠️ (12-Dec round-24) side bridge kis shipment ka
                        #    hai - track karte hain taaki wo kisi GALAT
                        #    order par use na ho.
                        "shipment_id": str((rec or {}).get("shipment_id") or ""),
                        "at": _stamp(),
                        "date": _today()}
        d["updated"] = _stamp()
        _write(BRIDGE_FILE, d)
    return {"ok": True, "side": side, "mobile": mob,
            "bridge": d[side][mob]["bridge"]}


def set_bridges(side, mobile, records):
    """Ek mobile ke saare bridge records ek hi write me save karo.

    `records`: {tracking_id: {bridge, pin, source}} - har shipment ke liye
    alag-alag write nahi, ek hi file write (fast + safe).

    ⚠️ (13-Dec round-28) Ab SAare per-shipment bridges `bridges` dict mein
    store hote hain (shipment_id -> {bridge, pin, source, date}), na ki
    sirf ek. `bridge` / `pin` / `source` field pehle wale valid bridge ka
    rakha hai (backward compat). `bridges_for(side, mobile)` se saare
    bridge nikale ja sakte hain.
    """
    side = side if side in SIDES else "tc"
    mob = _norm_mobile(mobile)
    if not mob or not records:
        return {"ok": False, "error": "mobile number or records required"}
    all_bridges = {}
    best = None
    best_sid = ""
    for sid, rec in records.items():
        if (rec or {}).get("bridge"):
            _sid = str(sid or "")
            all_bridges[_sid] = {
                "bridge": rec.get("bridge") or "",
                "pin": rec.get("pin") or "",
                "source": rec.get("source") or "",
                "shipment_id": _sid,
                "date": _today()}
            if best is None:
                best = rec
                best_sid = _sid
    if not best:
        return {"ok": False, "error": "no bridge number found"}
    with _lock:
        d = bridge_sides()
        d.setdefault(side, {})
        d[side][mob] = {
            "bridge": best.get("bridge") or "",
            "pin": best.get("pin") or "",
            "source": best.get("source") or "",
            # ⚠️ (12-Dec round-24) side bridge kis shipment ka hai - track
            #    karte hain taaki wo kisi GALAT order par use na ho.
            "shipment_id": best_sid,
            # Naya: saare per-shipment bridges
            "bridges": all_bridges,
            "at": _stamp(),
            "date": _today()}
        d["updated"] = _stamp()
        _write(BRIDGE_FILE, d)
    return {"ok": True, "side": side, "mobile": mob,
            "bridge": d[side][mob]["bridge"],
            "bridges_count": len(all_bridges)}


def bridges_for(side, mobile):
    """Ek mobile ke saare per-shipment bridges (side + mobile).

    Return: {tracking_id: {bridge, pin, source, date}, ...}
    Delivery boy / telecaller app apne har order ka alag bridge le sake is
    liye - sirf ek side-level bridge nahi.
    """
    mob = _norm_mobile(mobile)
    rec = (bridge_sides().get(side) or {}).get(mob) or {}
    return rec.get("bridges") or {}


def bridge_record(side, mobile):
    """Full bridge record (expired flag ke saath).

    Expired records expose blank bridge/PIN/display values.  The raw value is
    never returned to an API/UI caller.
    """
    mob = _norm_mobile(mobile)
    rec = (bridge_sides().get(side) or {}).get(mob) or {}
    view = bridgevalid.active(rec)
    out = dict(rec)
    out["mobile"] = mob
    out["expired"] = bool(view.get("expired"))
    out["valid"] = bool(view.get("valid"))
    out["date"] = rec.get("date") or ""
    out["bridge"] = view.get("bridge") or ""
    out["pin"] = view.get("pin") or ""
    out["display"] = view.get("display") or ""
    return out


def bridge_display_str(bridge, pin):
    """Bridge + PIN ek saath: '08069617777,132' (dial-ready)."""
    b = str(bridge or "").strip()
    p = str(pin or "").strip()
    if not b:
        return ""
    return "%s,%s" % (b, p) if p else b


def bridge_for(side, mobile):
    """Active (aaj ka) bridge number - expired record EMPTY deta hai."""
    rec = bridge_record(side, mobile)
    return "" if rec.get("expired") else (rec.get("bridge") or "")


def bridge_display(side, mobile):
    """Dial-ready bridge string: '08069617777,132' (expired = '')."""
    return bridge_record(side, mobile).get("display") or ""


def bridge_table():
    d = bridge_sides()
    mem = {m["mobile"]: m for m in leads.team()}
    out = {"tc": [], "dp": [], "expired": 0}
    for side in SIDES:
        for mob, rec in (d.get(side) or {}).items():
            view = bridgevalid.active(rec)
            expired = bool(view.get("expired"))
            if expired:
                out["expired"] = out.get("expired", 0) + 1
            out[side].append({
                "mobile": mob,
                "name": (mem.get(mob) or {}).get("name", mob),
                "bridge": view.get("bridge") or "",
                "pin": view.get("pin") or "",
                "display": view.get("display") or "",
                "expired": expired,
                "valid": bool(view.get("valid")),
                "date": rec.get("date") or "",
                "source": rec.get("source") or "",
                "at": rec.get("at") or "",
            })
    return out


def purge_expired_bridges():
    """Raat 12 baje ke baad purane bridge numbers hata do.

    User rule: "raat ke 12 baje hi bridge number and PIN kaam nahi krega"
    -> 00:00 IST par purane record DELETE (next day ke liye naya banana
    hoga).  Return: kitne expire hue.
    """
    n = 0
    with _lock:
        d = bridge_sides()
        changed = False
        for side in SIDES:
            for mob in list((d.get(side) or {}).keys()):
                if _bridge_expired((d.get(side) or {}).get(mob)):
                    del d[side][mob]
                    n += 1
                    changed = True
        if changed:
            d["updated"] = _stamp()
            d["purged_at"] = _stamp()
            _write(BRIDGE_FILE, d)
    return n


def bridge_purge_scheduler(stop_event=None):
    """Background thread - har raat 00:00 IST par expired bridge delete.

    Read-time par bhi expiry check hota hai (koi stale number kabhi
    dial nahi hoga) - ye thread sirf storage saaf karta hai.
    """
    last_purge_day = ""
    while True:
        try:
            now = _ist_now()
            day = now.strftime("%Y-%m-%d")
            # 00:00 IST ke baad, ek baar per day purge
            if now.hour == 0 and day != last_purge_day:
                n = purge_expired_bridges()
                last_purge_day = day
                if n:
                    print("[BRIDGE] %d expired bridge record(s) purged"
                          % n, flush=True)
        except Exception as e:
            print("[BRIDGE] purge thread error: %s" % e, flush=True)
        if stop_event is not None:
            if stop_event.wait(300):
                return
        else:
            time.sleep(300)


# ── FILTERING ────────────────────────────────────────────────────────────
def _module_excluded(sid, prefixes):
    up = str(sid or "").upper()
    for p in prefixes or []:
        if p and up.startswith(p):
            return True
    return False


def filter_tracking_ids(ids, cfg=None):
    """Global exclusion rule + module prefixes.

    Returns (kept, hidden_count).
    """
    cfg = cfg or config()
    prefixes = cfg.get("exclude_prefixes") or []
    kept = []
    hidden = 0
    for sid in ids:
        sid = str(sid or "").strip()
        if not sid:
            continue
        if store.is_shipment_excluded(sid) or _module_excluded(sid, prefixes):
            hidden += 1
            continue
        kept.append(sid)
    # order me rakho, duplicate hatao
    seen = set()
    out = []
    for s in kept:
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out, hidden


def _pin_of(row, det=None):
    """Customer pincode (detail se) warna delivery pincode."""
    pin = str((det or {}).get("pincode") or "").strip()
    if not pin:
        pin = str((row or {}).get("delivery_pincode") or "").strip()
    return pin


def _pin_for(sid, raw=None):
    """Pincode for one tracking ID - sabse fresh source pehle.

    1. customer detail ka pincode (sabse accurate)
    2. is run ke bulk-search record ka delivery_pincode (fresh)
    3. local store ka delivery_pincode (purana par sahi)
    """
    det = {}
    try:
        det = store.detail(sid) or {}
    except Exception:
        det = {}
    pin = str(det.get("pincode") or "").strip()
    if not pin:
        pin = str((raw or {}).get("delivery_pincode") or "").strip()
    if not pin:
        try:
            pin = str((store.get(sid) or {}).get("delivery_pincode")
                      or "").strip()
        except Exception:
            pin = ""
    return pin


def working_pincodes(cfg=None):
    """Serve pincodes - DELIVERY BOY AREAS se (union of active areas).

    ⚠️ Jo pincode delivery boy ke area me hai, wahi hum serve karte hain.
    Alag "serve pincode" list nahi - areas hi single source of truth hain
    (core/dpareas.py).

    Fallback order (jab admin ne abhi area define nahi kiya):
        1. config ki list
        2. purana pincode -> DP map (sheet hubs tab)
    """
    pins = set()
    try:
        pins = set(dpareas.serve_pincodes())
    except Exception:
        pins = set()
    if not pins:
        cfg = cfg or config()
        pins = set(str(p).strip() for p in (cfg.get("pincodes") or [])
                   if str(p).strip())
    if not pins:
        pins = set(pincode_dp_map().keys())
    return pins


def serve_pincode_list(cfg=None):
    """Sorted list (UI ke liye)."""
    return sorted(working_pincodes(cfg))


def dp_route_order():
    """Delivery boy mobiles - route / calling order (drag & drop)."""
    try:
        return list(dpareas.dp_order())
    except Exception:
        return []


# ── BAG -> TRACKING IDs ──────────────────────────────────────────────────
# Ek relay call me poora bag list nahi jaata - nginx 60 s par request
# maar deta hai. Isliye badi list (10k+) chhoti rounds me jaati hai aur
# har round ke baad cursor save hota hai (resume ke liye).
BAG_ROUND = int(os.environ.get("EKART_ADV_BAG_ROUND", "1200"))
BAG_DEADLINE = int(os.environ.get("EKART_ADV_BAG_DEADLINE", "40"))


def tracking_ids_from_bags(bag_ids, progress=None, cursor=0, round_size=None,
                            deadline_sec=None, on_round=None, accum_ids=None,
                            seen=None):
    """Bag IDs se tracking IDs (local store pehle, phir TMS).

    Returns (ids, missing, next_cursor).

    `cursor`       - kahan se shuru karna hai (resume ke liye)
    `round_size`   - ek relay call me kitne bag IDs (default BAG_ROUND)
    `deadline_sec` - ek call me max kitne second (nginx 60 s limit)
    `on_round`     - har round ke baad callback(done, total, ids, missing)
    `accum_ids`    - pehle se mili hui IDs (resume ke liye)
    `seen`         - pehle se dekhi hui IDs ka set (resume ke liye)
    """
    round_size = int(round_size or BAG_ROUND)
    deadline_sec = int(deadline_sec or BAG_DEADLINE)
    bags_data, index = store.bag_dataset()
    local = {}
    for b in bags_data:
        bid = (b.get("bag_tracking_id") or b.get("bag_id") or "").strip()
        if bid:
            local[bid.upper()] = b.get("shipment_ids") or []
    for sid, ids in (index or {}).items():
        local.setdefault(str(sid).upper(), list(ids or []))

    out = list(accum_ids or [])
    seen = set(seen) if seen is not None else set(out)
    missing = []
    bag_ids = [str(b or "").strip() for b in (bag_ids or [])]
    cur = int(cursor or 0)
    total = len(bag_ids)
    while cur < total:
        round_bags = bag_ids[cur:cur + round_size]
        # ── 1. local store me jo bags hain unke tracking IDs ──────────
        need_tms = []
        for bid in round_bags:
            key = bid.upper()
            ids = local.get(key)
            if ids:
                for s in ids:
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
            else:
                need_tms.append(bid)
            if progress:
                progress(len(out), 0, "bags: %s" % bid)
        # ── 2. bache hue bags TMS se (chunk 25, parallel wave) ─────────
        # ⚠️ 08-Dec: chunk 300 -> TMS "Bags not found" (525 failed calls,
        #    86 s / 300 bags). chunk 25 -> 0 failed, 11 s / 300 bags.
        if need_tms:
            try:
                recs = tms.bag_multi_track(
                    need_tms, chunk=25, timeout=280,
                    deadline=time.time() + deadline_sec)
            except Exception:
                recs = {}
            for bid, rec in (recs or {}).items():
                ids = (rec or {}).get("shipment_ids") or []
                for s in ids:
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
            try:
                if recs:
                    ingest.merge_bags(recs, store.DATA_DIR)
                    store.clear_cache()
                    bags_data, index = store.bag_dataset()
                    for b in bags_data:
                        bid = (b.get("bag_tracking_id")
                               or b.get("bag_id") or "").strip()
                        if bid:
                            local[bid.upper()] = b.get("shipment_ids") or []
            except Exception:
                pass
            # jo bag TMS se bhi nahi mila
            got = set(str(k).upper() for k in (recs or {}).keys())
            for bid in need_tms:
                if bid.upper() not in got and bid not in missing:
                    missing.append(bid)
        cur += len(round_bags)
        if on_round:
            try:
                on_round(cur, total, out, missing)
            except Exception:
                pass
    return out, missing, cur


# ── AUTO PINCODE-WISE DP ASSIGNMENT ──────────────────────────────────────
def pincode_dp_map():
    """pincode -> DP mobile (delivery-boy areas = primary, sheet = backup)."""
    out = {}
    try:
        pm = leads.pincode_map() or {}
    except Exception:
        pm = {}
    for pin, rec in pm.items():
        mob = _norm_mobile((rec or {}).get("mobile"))
        if pin and mob:
            out[str(pin).strip()] = mob
    # areas ka map upar - admin ki area assignment sabse upar
    try:
        for pin, mob in (dpareas.pincode_map() or {}).items():
            if pin and mob:
                out[str(pin).strip()] = mob
    except Exception:
        pass
    return out


def hub_dp_map():
    """hub -> DP mobile (Routes & Areas card 3 ka hub assignment)."""
    out = {}
    try:
        for hub, rec in (ops.hubs_map() or {}).items():
            if not hub:
                continue
            mob = _norm_mobile((rec or {}).get("dp"))
            if mob:
                out[str(hub).strip()] = mob
    except Exception:
        pass
    return out


def _hub_for(sid):
    """Shipment ka delivery hub (store se)."""
    try:
        s = store.get(sid) or {}
    except Exception:
        s = {}
    hub = str(s.get("delivery_hub") or "").strip()
    if not hub:
        try:
            det = store.detail(sid) or {}
            hub = str(det.get("hub_display_name") or "").strip()
        except Exception:
            hub = ""
    return hub


def _dp_list():
    """Active delivery-boy mobiles - route order me (area order pehle).

    Inactive team members / inactive areas ko assignment roster me nahi
    aana chahiye.  ``dpareas.dp_order()`` admin UI ke liye stale/inactive
    entries bhi rakhta hai, isliye assignment ke liye roster yahin filter
    hota hai.

    Area-only DPs backward compatibility ke liye eligible rehte hain, lekin
    agar us mobile ka team member inactive hai (ya role DP nahi hai) to
    active area entry use hone se usko roster me wapas nahi aa sakta.
    """
    out = []
    seen = set()

    team_by_mobile = {}
    try:
        stats = leads.team_stats() or {}
        members = stats.get("members") or []
        for member in members:
            mob = _norm_mobile(member.get("mobile"))
            if mob:
                team_by_mobile[mob] = member
        # Compatibility with older callers/tests that expose only ``dps``.
        if not members:
            for member in stats.get("dps") or []:
                mob = _norm_mobile(member.get("mobile"))
                if mob:
                    team_by_mobile[mob] = {
                        "mobile": mob, "role": "dp", "active": True}
    except Exception:
        team_by_mobile = {}

    area_by_mobile = {}
    try:
        for area in dpareas.areas() or []:
            mob = _norm_mobile(area.get("mobile"))
            if mob:
                area_by_mobile[mob] = area
    except Exception:
        area_by_mobile = {}

    def _eligible(mob):
        if not mob:
            return False
        member = team_by_mobile.get(mob)
        if member is not None:
            if member.get("active", True) is False:
                return False
            if str(member.get("role") or "").lower() not in ("dp", "both"):
                return False
        area = area_by_mobile.get(mob)
        if area is not None and area.get("active", True) is False:
            return False
        return True

    route = dp_route_order()
    for raw in route:
        mob = _norm_mobile(raw)
        if not mob or mob in seen or not _eligible(mob):
            continue
        seen.add(mob)
        out.append(mob)

    # Active team DPs jo route order me nahi hain unhe bhi include karo.
    for mob in sorted(team_by_mobile):
        if mob not in seen and _eligible(mob):
            seen.add(mob)
            out.append(mob)
    return out


def active_dp_order():
    """Public active DP roster - assignment and capacity fallback order."""
    return _dp_list()


def _tc_list():
    """Telecaller mobiles (equal distribution iske hisaab se)."""
    out = []
    seen = set()
    try:
        for m in leads.team_stats().get("tcs") or []:
            mob = _norm_mobile(m.get("mobile"))
            if mob and mob not in seen:
                seen.add(mob)
                out.append(mob)
    except Exception:
        pass
    return out


def assign_rows(rows, by="advance", tc=None, dp_by_pincode=True,
                pin_map=None, dps=None, keep_tc=False, stock_gate=True,
                enforce_capacity=True, roster_guard=True):
    """Pincode-wise DP assignment + EQUAL call distribution (ek file write).

    rows: [{shipment_id, pincode, dp?, tc?}]
    row["dp"] (agar diya hai) -> wahi delivery boy use hota hai (hub-wise
                     assignment isi tarah kaam karta hai - server khud DP
                     chunta hai, round-robin nahi).
    row["tc"] -> us lead ka existing / acting telecaller preserve karta hai.
    keep_tc=True  -> jis lead par telecaller pehle se hai usko wahi
                     telecaller milega (calls chal rahi hain to disturb
                     nahi hoti); sirf nayi leads ko sabse kam load wale
                     telecaller ke paas bheja jata hai.
    stock_gate=True -> sirf IN-STOCK orders ko delivery boy milega
                     (core/stockgate.py). Out-of-stock order ka DP
                     skip hota hai, telecaller assignment chalti rehti hai.
    enforce_capacity=False -> capacity ke hisaab se DP shift mat karo
                     (BUSY / same-lead retry me acting DP preserve hota hai).
    Returns {assigned, dp_used, pincode_hits, missing_pincode, tc_split}
    """
    if pin_map is None:
        pin_map = pincode_dp_map()
    if dps is None:
        dps = _dp_list()
    tcs = _tc_list()

    # Shipment exclusion = assignment BAND (prefix / pos4 / status / RTO).
    # Yeh guard low-level assignment path me hai taaki koi caller bhi
    # excluded shipment ko accidentally assign na kar sake.  Exclusion
    # lookup failure bhi fail-closed hai: unknown != allowed.
    safe_rows = []
    for _r in (rows or []):
        try:
            if not store.is_shipment_excluded(
                    str(_r.get("shipment_id") or "").strip()):
                safe_rows.append(_r)
        except Exception:
            continue
    rows = safe_rows

    # ── STOCK GATE (06-Dec) ────────────────────────────────────────────────
    # Out-of-stock order ko delivery boy NAHI milega. Telecaller (calls)
    # assignment chalti rehti hai - sirf DP block hota hai.
    stock_blocked = []
    _ok_rows = list(rows or [])
    if stock_gate:
        try:
            from core import stockgate
            # rows me item name nahi hota (run_rows sirf id+pin deta hai)
            # - store se ek lookup me bhar lete hain
            _miss_item = [str(r.get("shipment_id") or "")
                          for r in (rows or [])
                          if not (r.get("item") or r.get("item_names"))]
            if _miss_item:
                _imap = stockgate.items_for_ids(_miss_item)
                for _r in (rows or []):
                    if not (_r.get("item") or _r.get("item_names")):
                        _v = _imap.get(str(_r.get("shipment_id") or "")) or ""
                        if _v:
                            _r["item"] = _v
            _ok_rows, stock_blocked = stockgate.gate_rows(rows, item_key="item")
        except Exception as e:
            # ⚠️ (09-Dec) BUG FIX - FAIL OPEN! Pehle exception aane par
            #    `stock_blocked = []` + `_ok_rows = list(rows)` ho jata
            #    tha -> gate bilkul chal hi nahi pata tha -> OUT-OF-STOCK
            #    orders bhi delivery boy ko assign ho jate the. Ab
            #    FAIL CLOSED: sab rows block, reason me error.
            _err = "%s: %s" % (type(e).__name__, str(e)[:120])
            stock_blocked = []
            for _r in (rows or []):
                _rr = dict(_r)
                _rr["_stock_reason"] = "stock gate error"
                _rr["_stock_label"] = _err
                _rr["_stock_available"] = None
                stock_blocked.append(_rr)
            _ok_rows = []
    rows = _ok_rows
    blocked_by_reason = {}
    for _b in stock_blocked:
        _k = _b.get("_stock_reason") or "blocked"
        blocked_by_reason[_k] = blocked_by_reason.get(_k, 0) + 1

    with leads.assignment_lock():
        a = leads.assignments()
        now = _stamp()
        tc_i = 0
        n = 0
        hits = 0
        miss = 0
        fixed_dp = 0
        tc_split = {}
        dp_split = {}
        # telecaller load (kitni calls already hain) - equal sharing ke liye
        load = {}
        for _rec in a.values():
            _t = _rec.get("tc") or ""
            if _t:
                load[_t] = load.get(_t, 0) + 1
        dp_changed = 0
        tc_order = {m: i for i, m in enumerate(tcs)}
        for row in rows:
            sid = str(row.get("shipment_id") or "").strip()
            if not sid:
                continue
            pin = str(row.get("pincode") or "").strip()
            dp = str(row.get("dp") or "").strip()
            # ⚠️ (10-Dec) ROSTER GUARD: hub-map / pincode-map ka DP
            #    number sirf tabhi use hota hai jab wo ADMIN KE ROSTER
            #    me hai. Nahi to stale number (purane sheet ke DP) par
            #    parcel chala jata tha. Same-lead retry me acting DP ko
            #    preserve karne ke liye guard band kiya ja sakta hai.
            if roster_guard and dp and (not dps or dp not in dps):
                dp = ""
            if dp:
                # server ne khud DP chuna hai (pincode-wise) - use it
                fixed_dp += 1
            else:
                if dp_by_pincode and pin and pin in pin_map:
                    _pd = str(pin_map[pin] or "").strip()
                    if _pd and (not roster_guard or _pd in dps):
                        dp = _pd
                        hits += 1
                if not dp:
                    # ⚠️ (12-Dec round-23) STRICT: round-robin fallback
                    #    BAND. Pincode map me DP nahi mila -> koi DP
                    #    assign nahi hoga (calls/telecaller chalti rahe).
                    miss += 1
            rec = a.get(sid) or {}
            # row-level TC preferred value (same lead / acting TC) pehle.
            row_tc = str(row.get("tc") or "").strip()
            t = row_tc or str(tc or "").strip()
            if not row_tc and t and tcs and t not in tcs:
                t = ""
            if not t and tcs:
                if keep_tc and rec.get("tc") in tcs:
                    # purana telecaller chal raha hai - use mat badlo
                    t = rec.get("tc")
                else:
                    # calls EQUALLY distribute (sabse kam load wala)
                    t = min(tcs, key=lambda x: (load.get(x, 0), tc_order[x]))
                    load[t] = load.get(t, 0) + 1
            if dp:
                if rec.get("dp") and rec.get("dp") != dp:
                    dp_changed += 1
                rec["dp"] = dp
                dp_split[dp] = dp_split.get(dp, 0) + 1
            if t:
                rec["tc"] = t
                tc_split[t] = tc_split.get(t, 0) + 1
            rec["at"] = now
            rec["by"] = by
            if pin:
                rec["pincode"] = pin
            a[sid] = rec
            n += 1
        # ── STOCK GATE: blocked order ka PURANA delivery boy hatao ───────────
        # User rule (06-Dec): out-of-stock order par delivery boy nahi rehna
        # chahiye - jo pehle se laga hai use bhi hata dete hain. Telecaller
        # (calls) assignment chalti rehti hai.
        stock_unassigned = 0
        for _b in stock_blocked:
            _sid = str(_b.get("shipment_id") or "").strip()
            if not _sid:
                continue
            _rec = a.get(_sid) or {}
            if _rec.get("dp"):
                _rec["dp"] = ""
                stock_unassigned += 1
            # telecaller assign (calls flow nahi tootni chahiye)
            if not _rec.get("tc") and tcs:
                _t = min(tcs, key=lambda x: (load.get(x, 0), tc_order[x]))
                load[_t] = load.get(_t, 0) + 1
                _rec["tc"] = _t
                tc_split[_t] = tc_split.get(_t, 0) + 1
            _rec["stock_blocked"] = _b.get("_stock_reason") or "blocked"
            _rec["stock_blocked_at"] = now
            a[_sid] = _rec
        leads.save_assignments(a)          # ek hi write
    # ── DP CAPACITY LIMIT ────────────────────────────────────────────────
    # ⚠️ (12-Dec round-23) STRICT RULE: delivery boy assignment SIRF
    #    pincode se hoti hai - capacity cross hone par parcel DOOSRE DP
    #    ko shift NAHI hoga (pincode rule toot'ta tha). Shift band hai:
    #    overloaded DP ke parcels usi DP ke queue me rahenge.
    cap = {}
    if enforce_capacity:
        try:
            from core import capacity
            cap = capacity.enforce(rows, by=by)
        except Exception:
            cap = {}
    # ── AUDIT: auto assignment bhi log me (B3) ──────────────────────────
    # Har delivery boy ke liye ek event (kitne IDs us par gaye).
    try:
        for _dp, _cnt in (dp_split or {}).items():
            if _dp:
                leads.log_assignment("assign", [], dp=_dp, tc="", by=by,
                                     note="auto assign", source="auto",
                                     count=_cnt)
    except Exception:
        pass
    return {"assigned": n, "capacity": cap, "dp_used": len(set(
        r.get("dp") for r in rows if r.get("dp"))),
        "pincode_hits": hits, "missing_pincode": miss,
        "dps": len(dps), "tcs": len(tcs), "dp_changed": dp_changed,
        "fixed_dp": fixed_dp,
        "stock_blocked": len(stock_blocked),
        "stock_blocked_by": blocked_by_reason,
        "stock_blocked_sample": stock_blocked[:10],
        "stock_unassigned": stock_unassigned,
        "tc_split": tc_split, "dp_split": dp_split}


# ── STOCK RECOVERY (12-Dec round-23) ─────────────────────────────────────
def recover_stock_blocked(by="stock-recovery", limit=1500):
    """Stock gate se BLOCK ho chuke parcels - stock ab available hai to
    wapas delivery boy ko assign karo (strict pincode rule).

    ⚠️ USER RULE (12-Dec): "jo product stock me available hai vo shipment
       delivery boy ko assign hoti hai automatic" + "item name match hua
       toh vo product aayega - hume product match keyword se khelna hai".

       Pehle: keyword add / stock update karne ke baad purane blocked
       parcels ko MANUALLY assign karna padta tha (admin ne "Pain Relief"
       keyword + in-stock kiya, fir bhi parcel delivery boy ko nahi gaya
       kyunki stock-block flag purana pada reh gaya tha).

       Ab: keyword/stock change hote hi ye pass chalta hai -
         * sirf wahi parcels jinke DP stock gate ki wajah se hata tha
           (`stock_blocked` flag + koi DP nahi)
         * naya stock gate check (per-item keyword match)
         * pincode map se DP resolve (strict - fallback NAHI)
         * telecaller (calls) assignment chalti rehti hai - naya TC nahi
           banaya jata (purana flow nahi tootna chahiye)
    """
    out = {"ok": True, "checked": 0, "assigned": 0, "stock_ok": 0,
           "stock_blocked": 0, "no_pincode_dp": 0, "excluded": 0,
           "ids": []}
    try:
        a = leads.assignments() or {}
    except Exception as e:
        return {"ok": False, "assigned": 0,
                "error": "%s: %s" % (type(e).__name__, e)}
    cands = []
    for sid, rec in a.items():
        rec = rec or {}
        if rec.get("dp"):
            continue                      # already assigned
        if not rec.get("stock_blocked"):
            continue                      # sirf stock-blocked wale
        cands.append(str(sid))
    if not cands:
        return out
    cands = cands[:limit]
    out["checked"] = len(cands)
    pm = pincode_dp_map()
    dps = _dp_list()
    if not dps:
        return out
    store.load()
    try:
        from core import stockgate
        imap = stockgate.items_for_ids(cands)
    except Exception:
        imap = {}
    rows = []
    for sid in cands:
        pin = _pin_for(sid)
        if not pin:
            try:
                pin = str((a.get(sid) or {}).get("pincode") or "").strip()
            except Exception:
                pin = ""
        rows.append({"shipment_id": sid, "pincode": pin,
                     "item_names": imap.get(sid) or "",
                     "item": imap.get(sid) or ""})
    # exclusion / terminal safeguard
    safe = []
    for r in rows:
        try:
            if store.is_shipment_excluded(str(r.get("shipment_id") or "")):
                out["excluded"] += 1
                continue
        except Exception:
            out["excluded"] += 1
            continue
        safe.append(r)
    if not safe:
        return out
    try:
        ok_rows, blocked = stockgate.gate_rows(safe, item_key="item_names")
    except Exception as e:
        out["ok"] = False
        out["error"] = "%s: %s" % (type(e).__name__, e)
        return out
    out["stock_ok"] = len(ok_rows)
    out["stock_blocked"] = len(blocked)
    assigned = []
    dp_split = {}
    with leads.assignment_lock():
        a2 = leads.assignments() or {}
        now = _stamp()
        for r in ok_rows:
            sid = str(r.get("shipment_id") or "")
            pin = str(r.get("pincode") or "").strip()
            dp = str(pm.get(pin) or "").strip()
            if not dp or dp not in dps:
                out["no_pincode_dp"] += 1
                continue
            rec = a2.get(sid) or {}
            rec["dp"] = dp
            rec["at"] = now
            rec["by"] = by
            if pin:
                rec["pincode"] = pin
            # purana stock-block flag hatao (ab stock available hai)
            rec.pop("stock_blocked", None)
            rec.pop("stock_blocked_at", None)
            a2[sid] = rec
            assigned.append(sid)
            dp_split[dp] = dp_split.get(dp, 0) + 1
        if assigned:
            leads.save_assignments(a2)
    out["assigned"] = len(assigned)
    out["dp_split"] = dp_split
    out["ids"] = assigned[:50]
    if assigned:
        try:
            for _dp, _cnt in dp_split.items():
                leads.log_assignment("assign", [], dp=_dp, tc="", by=by,
                                     note="stock recovery (stock ab available)",
                                     source="auto", count=_cnt)
        except Exception:
            pass
        print("[ADVANCE] stock recovery - %d parcel ab delivery boy ke paas "
              "(pincode + stock match)" % len(assigned), flush=True)
    return out


def auto_assign_dp(ids, by="advance-auto", hub_first=False, force=False,
                   preferred_dp="", preferred_tc="",
                   preferred_tc_by_sid=None):
    """Delivery-boy assignment for the given tracking IDs.

    ⚠️ (12-Dec round-23) STRICT RULE (user confirm): delivery-boy
       assignment SIRF PINCODE se hoti hai -
         1. PINCODE-wise - delivery-boy area ka pincode map  ★ ONLY
         2. HUB-wise fallback     - BAND
         3. Route-order round-robin fallback - BAND
       Pincode map me koi DP nahi (ya roster me nahi) -> us shipment ko
       KOI delivery boy nahi milega (calls/telecaller chalti rahegi).

    ``hub_first=True`` -> confirm hone wale order me purana DP override
    hota hai (naya pincode DP lagta hai).
    ``force=True`` -> reopened ``lead`` flow: existing DP bhi override
    hota hai (purana DP retain nahi hota).

    Already assigned rows normal mode me skip hote hain. Stock gate aur DP
    capacity dono established ``assign_rows()`` flow se apply hote hain
    (capacity shift BAND - pincode rule toot'ta tha).
    """
    store.load()
    a = leads.assignments()
    pm = pincode_dp_map()
    dps = _dp_list()
    if not dps:
        return {"ok": False, "assigned": 0,
                "error": "no delivery boy in the team list"}
    tcs = _tc_list()
    pref_dp = _norm_mobile(preferred_dp)
    pref_tc = _norm_mobile(preferred_tc)
    tc_by_sid = preferred_tc_by_sid or {}
    rows = []
    hub_hits = 0
    no_dp = 0
    # item names (stock gate ke liye) - ek hi lookup
    _im = {}
    try:
        from core import stockgate
        _im = stockgate.items_for_ids([str(i) for i in (ids or [])])
    except Exception:
        _im = {}
    for sid in ids or []:
        sid = str(sid or "").strip()
        if not sid:
            continue
        # ⚠️ Shipment exclusion = retry/assignment BAND. Excluded ID ko
        #    delivery boy ya telecaller ke queue me wapas nahi jaana chahiye.
        #    Lookup failure bhi assignment rokega (fail closed).
        try:
            if store.is_shipment_excluded(sid):
                continue
        except Exception:
            continue
        rec = a.get(sid) or {}
        pin = _pin_for(sid)
        hub = _hub_for(sid)
        existing_dp = _norm_mobile(rec.get("dp") or "")

        # ⚠️ (10-Dec round-14) PINCODE-WISE PEHLE - user rule: confirm
        #    hote hi order us pincode ke delivery boy ko jaayega.
        #    HUB map sirf fallback hai (jab pincode map me DP na ho).
        # Resolve each rule in strict priority order. An inactive/stale DP
        # from the pincode map must not prevent the valid hub fallback.
        dp = ""
        # ⚠️ (12-Dec round-23) STRICT RULE (user confirm):
        #    "delivery boy ko jo pincode assign huye hai vo shipment aayegi"
        #    + stock gate. Delivery boy assignment SIRF pincode se hoti hai.
        #    HUB fallback aur route-order round-robin fallback BAND -
        #    pincode map me DP nahi mila to koi DP assign NAHI hoga
        #    (calls/telecaller assignment chalti rahegi).
        pin_dp = str(pm.get(pin) or "").strip()
        if pin_dp in dps:
            dp = pin_dp
        elif pref_dp in dps and not pin:
            # pref_dp (acting DP) sirf tab - jab shipment ka pincode hi
            # na ho. Pincode hai aur map me nahi -> koi naya DP nahi.
            dp = pref_dp

        # Normal mode me already assigned DP ko hamesha preserve karo -
        # chahe map mile ya na mile (pehle yahan round-robin se overwrite
        # ho sakta tha).  ``hub_first`` confirm mode me map milne par
        # override karta hai; map na mile to existing DP retain hota hai.
        # ``force`` (reopened lead) dono cases me rule-based assignment
        # karta hai.
        if existing_dp and not force:
            if not hub_first:
                continue
            if not dp:
                continue
        if not dp:
            # ⚠️ (12-Dec round-23) STRICT: koi fallback nahi - DP empty
            #    chhod do (telecaller/calls flow continue karega).
            no_dp += 1
        row_tc = _norm_mobile(tc_by_sid.get(sid) or "")
        if not row_tc:
            row_tc = pref_tc if pref_tc in tcs else ""
        if not row_tc:
            row_tc = _norm_mobile(rec.get("tc") or "")
        rows.append({"shipment_id": sid, "pincode": pin, "hub": hub, "dp": dp,
                     "tc": row_tc, "item": _im.get(sid) or ""})
    if not rows:
        return {"ok": True, "assigned": 0, "skipped": len(ids or [])}
    # keep_tc=True -> chal rahi call ka telecaller nahi badalta (DP change
    # hota hai, TC nahi).
    out = assign_rows(rows, by=by, dp_by_pincode=False, keep_tc=True)
    return {"ok": True, "assigned": out["assigned"],
            "pincode_hits": out["pincode_hits"], "hub_hits": hub_hits,
            "no_pincode_dp": no_dp,
            "no_dp": no_dp,
            "stock_blocked": out.get("stock_blocked") or 0,
            "stock_blocked_by": out.get("stock_blocked_by") or {},
            "capacity": out.get("capacity") or {},
            "dp_split": out.get("dp_split") or {}}


# ── OPEN / RETRY LEAD ASSIGNMENT ─────────────────────────────────────────
def assign_lead(ids, by="lead-retry", force_dp=False, preferred_dp="",
                preferred_tc="", preferred_dp_by_sid=None,
                preferred_tc_by_sid=None):
    """Lead ko wapas open/retry karo aur missing assignment bhar do.

    User rule (11-Dec):
      * status wapas ``lead`` / ``pending`` hua -> lead AS PER RULE dubara
        assign ho (pincode -> hub -> route order),
      * delivery boy ne ``busy`` mark kiya -> usi DP aur usi lead par retry,
      * team cancel / deliver nahi karti -> same lead retry queue me rehta hai.

    ``force_dp=True`` (reopened lead) established ``auto_assign_dp()`` path
    use karta hai, jisme stock gate + capacity enforcement bhi hota hai.
    Busy / not-delivered retry me current / acting DP aur TC preserve hote
    hain; capacity unhe doosre DP par shift nahi karti.

    Excluded shipments yahan assign nahi hoti - exclusion ke baad retry band.
    """
    store.load()
    wanted = []
    seen = set()
    for raw in (ids or []):
        sid = str(raw or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        wanted.append(sid)
    if not wanted:
        return {"ok": True, "assigned": 0, "excluded": 0,
                "requested": 0, "force_dp": bool(force_dp)}

    eligible = []
    excluded = 0
    for sid in wanted:
        try:
            hidden = bool(store.is_shipment_excluded(sid))
        except Exception:
            # Unknown exclusion result = do not assign.
            hidden = True
        if hidden:
            excluded += 1
            continue
        eligible.append(sid)
    if not eligible:
        return {"ok": True, "assigned": 0, "excluded": excluded,
                "requested": len(wanted), "force_dp": bool(force_dp)}

    pref_dp = _norm_mobile(preferred_dp)
    pref_tc = _norm_mobile(preferred_tc)
    dp_by_sid = preferred_dp_by_sid or {}
    tc_by_sid = preferred_tc_by_sid or {}

    if force_dp:
        # Reopened LEAD: pincode -> hub -> route-order RR. Existing DP
        # override hota hai, aur stock/capacity rules same path se lagte hain.
        out = auto_assign_dp(
            eligible, by=by or "lead-retry", hub_first=True, force=True,
            preferred_tc=pref_tc, preferred_tc_by_sid=tc_by_sid)
        out.update({"excluded": excluded, "requested": len(wanted),
                    "force_dp": True, "preserved": False})
        return out

    # Same-lead retry (BUSY / not-delivered / blank): current assignment ko
    # preserve karo.  Stock/capacity doosre DP par shift kar sakte hain,
    # isliye preserve path me unhe bypass kiya gaya hai.  Jinke paas DP
    # assignment hi nahi hai, unhe normal pincode -> hub -> round-robin path
    # se fill karo (stock gate + capacity bhi).
    preserve_rows = []
    missing_ids = []
    with leads.assignment_lock():
        a = leads.assignments()
        for sid in eligible:
            rec = a.get(sid) or {}
            dp = _norm_mobile(dp_by_sid.get(sid) or "") or \
                _norm_mobile(rec.get("dp") or "")
            # The acting assignment (snapshot) wins.  Actor mobile is only
            # a fallback when no assignment existed yet; it must never
            # switch an existing lead to a different DP/TC.
            if pref_dp and not dp:
                dp = pref_dp
            tc = _norm_mobile(tc_by_sid.get(sid) or "") or \
                _norm_mobile(rec.get("tc") or "")
            if pref_tc and not tc:
                tc = pref_tc
            if dp:
                preserve_rows.append({
                    "shipment_id": sid,
                    "pincode": _pin_for(sid),
                    "hub": _hub_for(sid),
                    "dp": dp,
                    "tc": tc,
                    "item": "",
                })
            else:
                missing_ids.append(sid)

    out = {"assigned": 0, "dp_used": 0, "pincode_hits": 0,
           "missing_pincode": 0, "tc_split": {}, "dp_split": {},
           "stock_blocked": 0, "stock_blocked_by": {},
           "capacity": {}}
    if preserve_rows:
        kept = assign_rows(
            preserve_rows, by=by or "lead-retry", dp_by_pincode=False,
            dps=[], keep_tc=True, stock_gate=False, enforce_capacity=False,
            roster_guard=False)
        out.update(kept)
        out["preserved_count"] = len(preserve_rows)
    if missing_ids:
        filled = auto_assign_dp(
            missing_ids, by=by or "lead-retry", hub_first=True, force=False,
            preferred_tc=pref_tc, preferred_tc_by_sid=tc_by_sid)
        out["assigned"] = int(out.get("assigned") or 0) + \
            int(filled.get("assigned") or 0)
        out["dp_used"] = int(out.get("dp_used") or 0) + \
            int(filled.get("dp_used") or 0)
        out["pincode_hits"] = int(out.get("pincode_hits") or 0) + \
            int(filled.get("pincode_hits") or 0)
        out["missing_pincode"] = int(out.get("missing_pincode") or 0) + \
            int(filled.get("missing_pincode") or 0)
        out["missing_filled"] = len(missing_ids)
        out["stock_blocked"] = int(out.get("stock_blocked") or 0) + \
            int(filled.get("stock_blocked") or 0)
        out["capacity"] = filled.get("capacity") or {}
        for key in ("tc_split", "dp_split"):
            merged = dict(out.get(key) or {})
            for k, v in (filled.get(key) or {}).items():
                merged[k] = merged.get(k, 0) + v
            out[key] = merged
    out.setdefault("preserved_count", 0)
    out.update({"excluded": excluded, "requested": len(wanted),
                "force_dp": False,
                "preserved": bool(out.get("preserved_count"))})
    try:
        leads.log_assignment(
            "assign", eligible, by=by or "lead-retry",
            note="same lead retry - delivery boy / telecaller preserved",
            source="lead_retry", count=len(eligible))
    except Exception:
        pass
    return out


# ── RE-APPLY (routes change ke baad, bina TMS run ke) ─────────────────────
def latest_asset_run():
    """Latest run jisme permanent data asset hai."""
    rs = runs()
    best = ""
    for rid, rec in rs.items():
        if not asset_exists(rid):
            continue
        if not best:
            best = rid
            continue
        cur = rs.get(best) or {}
        if (rec.get("created_ts") or 0) >= (cur.get("created_ts") or 0):
            best = rid
    return best


def _asset_pins(asset):
    """Asset se shipment_id -> pincode map (chunked run ke liye).

    ⚠️ (09-Dec) chunked run ka manifest me "records" hamesha {} hota
       hai (data part files me hota hai). Pincode ke liye manifest me
       "all_pins" hota hai - purane runs (map na ho) ke liye fallback
       store lookup hai.
    """
    rp = (asset or {}).get("all_pins") or {}
    if isinstance(rp, dict):
        return rp
    return {}


def run_rows(run_id=None):
    """Current working rows (shipment_id + pincode) for a run.

    Serve pincodes ke hisaab se filter - asset ka permanent data use hota
    hai, koi TMS call nahi.
    """
    run_id = run_id or latest_asset_run()
    if not run_id:
        return "", []
    asset = load_asset(run_id) or {}
    ids = asset.get("tracking_ids") or []
    cfg = config()
    pins = working_pincodes(cfg)
    recs = asset.get("records") or {}
    pinmap = _asset_pins(asset)
    rows = []
    for sid in ids:
        pin = pinmap.get(sid) or _pin_for(sid, recs.get(sid) or {})
        if cfg.get("use_pincode_filter") and pins and pin not in pins:
            continue
        rows.append({"shipment_id": sid, "pincode": pin})
    return run_id, rows


def bridges_missing(rows, sides=("tc", "dp")):
    """Jin telecaller / delivery boy ke paas bridge number nahi hai, unke
    liye TMS se bridge number banao.

    Naye delivery boy ko uske route ka bridge chahiye - bina poora
    Advance Filter dobara chalaye. Sirf wahi bante hain jinke bridge
    number pehle se nahi hain.
    """
    a = leads.assignments()
    sides_data = bridge_sides()
    by = {"tc": {}, "dp": {}}
    for r in rows or []:
        sid = str(r.get("shipment_id") or "").strip()
        if not sid:
            continue
        rec = a.get(sid) or {}
        for side in sides:
            mob = _norm_mobile(rec.get(side))
            if mob:
                by[side].setdefault(mob, []).append(sid)
    out = {"tc": 0, "dp": 0, "made": []}
    for side in sides:
        order = dp_route_order() if side == "dp" else []
        mobiles = sorted(by[side].keys(),
                         key=lambda m: (order.index(m) if m in order else 9999,
                                        m))
        for mob in mobiles:
            cur = (sides_data.get(side) or {}).get(mob) or {}
            # ⚠️ (08-Dec) Bridge DAY-SCOPED hai (IST midnight ke baad
            #    expire). Purana bridge "already hai" maan ke skip karne
            #    se delivery boy ko expired number milta tha.
            if cur.get("bridge") and not _bridge_expired(cur):
                continue          # AAJ ka bridge hai - chhod do
            ids = by[side][mob]
            bm = tms.bridge_many(ids, phone=mob, timeout=120, workers=6,
                                 owner="advance-bridge-%s" % side)
            good = sum(1 for rec in (bm or {}).values() if rec.get("bridge"))
            if good:
                set_bridges(side, mob, bm)
                try:
                    ingest.merge_bridge(bm, store.DATA_DIR)
                except Exception:
                    pass
            out[side] += good
            out["made"].append({"side": side, "mobile": mob, "count": good})
    return out


def reapply(run_id=None, by="routes"):
    """Routes/areas change ke baad working data + assignment refresh.

    * Koi TMS call NAHI chalti - sirf permanent asset (jo pehle se
      download ho chuka hai) use hota hai.
    * Naye pincode serve list me aaye to uske rows working data me aa
      jaate hain aur delivery boy / telecaller dobara assign hota hai.
    * Chal rahi calls disturb nahi hoti (purana telecaller wahi rehta hai).
    """
    run_id, rows = run_rows(run_id)
    if not run_id:
        return {"ok": False, "assigned": 0,
                "error": "no Advance Filter run with a data asset yet"}
    if not rows:
        update_run(run_id, working_count=0, assigned=0)
        return {"ok": True, "run_id": run_id, "working": 0, "assigned": 0,
                "serve_pincodes": len(working_pincodes())}
    ar = assign_rows(rows, by=by, keep_tc=True)
    update_run(run_id, working_count=len(rows), assigned=ar["assigned"],
               tc_split=ar.get("tc_split") or {},
               dp_split=ar.get("dp_split") or {},
               reapplied=_stamp())
    _log(run_id, "routes re-applied - %d working row(s), %d assigned "
                 "(%d delivery boy changed)" % (len(rows), ar["assigned"],
                                               ar.get("dp_changed") or 0))
    return {"ok": True, "run_id": run_id, "working": len(rows),
            "assigned": ar["assigned"],
            "dp_changed": ar.get("dp_changed") or 0,
            "pincode_hits": ar.get("pincode_hits") or 0,
            "serve_pincodes": len(working_pincodes()),
            "tc_split": ar.get("tc_split") or {},
            "dp_split": ar.get("dp_split") or {}}


# ── WORKING ROWS (the main working data) ─────────────────────────────────
def working_rows(run_id, pincode=None, q=None, limit=500, offset=0):
    """Pincode-wise working rows (asset + store + PII + assignments + bridge)."""
    run = run_info(run_id)
    asset = load_asset(run_id) or {}
    ids = asset.get("tracking_ids") or []
    cfg = config()
    pins = working_pincodes(cfg)
    a = leads.assignments()
    mem = {m["mobile"]: m for m in leads.team()}
    sm = ops.status_map()
    store.load()

    rows = []
    recs = asset.get("records") or {}
    pinmap = _asset_pins(asset)
    for sid in ids:
        if store.is_shipment_excluded(sid):
            continue
        row = store.get(sid) or {}
        det = {}
        try:
            det = store.detail(sid) or {}
        except Exception:
            det = {}
        pin = pinmap.get(sid) or _pin_for(sid, recs.get(sid) or {})
        if cfg.get("use_pincode_filter") and pins and pin not in pins:
            continue
        if pincode and pin != str(pincode):
            continue
        rec = a.get(sid) or {}
        dp = rec.get("dp") or ""
        tc = rec.get("tc") or ""
        if q:
            hay = " ".join([sid, pin, str(row.get("item_names") or ""),
                            str(row.get("delivery_hub") or ""),
                            str(det.get("customer_name") or "")]).lower()
            if str(q).lower() not in hay:
                continue
        rows.append({
            "shipment_id": sid,
            "pincode": pin,
            "customer_name": det.get("customer_name") or "",
            "customer_mobile": det.get("customer_mobile") or "",
            "item": row.get("item_names") or "",
            "cod": row.get("total_price") or 0,
            "hub": row.get("delivery_hub") or "",
            "current_hub": row.get("current_hub") or "",
            "status": row.get("status") or "",
            "status_group": row.get("status_group") or "",
            "bag_id": row.get("bag_id") or "",
            "dp": dp,
            "dp_name": (mem.get(dp) or {}).get("name", dp),
            "tc": tc,
            "tc_name": (mem.get(tc) or {}).get("name", tc),
            "bridge_tc": bridge_for("tc", tc),
            "bridge_dp": bridge_for("dp", dp),
            "lead_status": (sm.get(sid) or {}).get("status") or "",
        })
    total = len(rows)
    # route order: jis delivery boy ko drag & drop me pehle rakha hai,
    # uska route PEHLE dikhta hai (pehli calling, doosri, teesri...)
    route = {m: i for i, m in enumerate(dp_route_order())}
    rows.sort(key=lambda r: (route.get(r.get("dp") or "", 9999),
                             str(r.get("pincode") or ""),
                             str(r.get("shipment_id") or "")))
    if limit:                       # limit=0 -> sab rows (pagination app side)
        rows = rows[offset:offset + limit]
    elif offset:
        rows = rows[offset:]
    return {"total": total, "rows": rows, "run_id": run_id,
            "run": run, "pincodes": sorted(pins)}


def pincode_summary(run_id):
    """Pincode-wise counts of the working data."""
    run = run_info(run_id)
    asset = load_asset(run_id) or {}
    ids = asset.get("tracking_ids") or []
    cfg = config()
    pins = working_pincodes(cfg)
    store.load()
    counts = {}
    dp_of_pin = {}
    pm = pincode_dp_map()
    recs = asset.get("records") or {}
    pinmap = _asset_pins(asset)
    for sid in ids:
        if store.is_shipment_excluded(sid):
            continue
        pin = pinmap.get(sid) or _pin_for(sid, recs.get(sid) or {})
        if cfg.get("use_pincode_filter") and pins and pin not in pins:
            continue
        counts[pin] = counts.get(pin, 0) + 1
        if pin in pm:
            dp_of_pin[pin] = pm[pin]
    out = [{"pincode": p, "count": c, "dp": dp_of_pin.get(p, "")}
           for p, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"run_id": run_id, "total": sum(counts.values()),
            "pincodes": out, "run": run}


# ── PIPELINE ─────────────────────────────────────────────────────────────
def start(bag_ids, cfg=None, run_id=None):
    """Advance Filter run start (background job)."""
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    bags = [str(b).strip() for b in (bag_ids or []) if str(b).strip()]
    if not bags:
        return {"ok": False, "error": "Enter at least one bag ID"}
    # VPN check - tunnel down hai to TMS tak koi request nahi pahunchegi,
    # run fail hoga. Abhi hi rok do aur clear reason batao.
    try:
        vr = tms.vpn_ready()
        if not vr.get("ok"):
            return {"ok": False,
                    "error": "The VPN laptop is not connected to Accops "
                             "(%s). Open Accops HySecure on the VPN laptop, "
                             "log in, then run again."
                             % (vr.get("reason") or "VPN OFF"),
                    "vpn": vr}
    except Exception:
        pass
    if _run_lock.locked():
        return {"ok": False, "error": "An advance run is already in progress"}
    cfg = cfg or config()
    rid = run_id or ("adv_" + time.strftime("%Y%m%d_%H%M%S") +
                     "_" + os.urandom(2).hex())
    # badi bag list run record me nahi - file me (JSON chhota rehta hai,
    # warna har update par 2 MB ka JSON rewrite hota)
    bags_inline = len(bags) <= BAGS_INLINE_MAX
    if not bags_inline:
        write_bags_file(rid, bags)
    rec = {
        "id": rid, "created": _stamp(), "created_ts": time.time(),
        "status": "running", "phase": "starting", "step": "",
        "bags": (bags if bags_inline else []), "bags_total": len(bags),
        "bags_file": (not bags_inline),
        "tracking_ids": 0, "excluded": 0, "found": 0,
        "working_count": 0, "assigned": 0,
        "bridge_tc": 0, "bridge_dp": 0, "error": "", "log": [],
    }
    rs = runs()
    rs[rid] = rec
    save_runs(rs)

    def work(progress):
        return _pipeline(rid, bags, cfg, progress)

    job_id = jobs.start(work, kind="advance", meta={"run_id": rid,
                                                    "bags": len(bags)})
    update_run(rid, job_id=job_id)
    return {"ok": True, "job_id": job_id, "run_id": rid,
            "bags": len(bags)}


def _pipeline(run_id, bags, cfg, progress):
    with _run_lock:
        # progress optional hai (background job deta hai, test nahi)
        if progress is None:
            def progress(done=0, total=0, message=""):
                return None
        try:
            work = load_work(run_id) or {}
            # ── 1. bag IDs -> tracking IDs (chunked + checkpoint) ─────
            update_run(run_id, phase="extracting", step="Reading bag IDs")
            ids = list(work.get("ids") or [])
            seen = set(ids)
            missing_prev = list(work.get("missing") or [])
            cursor = int(work.get("bag_cursor") or 0)
            if cursor < len(bags):
                _log(run_id, "extracting tracking IDs from %d bag(s) "
                             "(starting at %d)" % (len(bags), cursor))

                def _save_round(done, total, got, miss):
                    work["ids"] = got
                    work["missing"] = miss
                    work["bag_cursor"] = done
                    work["updated"] = _stamp()
                    save_work(run_id, work)
                    update_run(run_id, tracking_ids=len(got),
                               step="Reading bag IDs (%d/%d)" % (done, total))
                    progress(done, total, "reading bags %d/%d" % (done, total))

                ids, missing_new, cursor = tracking_ids_from_bags(
                    bags, progress=lambda d, t, m: progress(d, 0, m),
                    cursor=cursor, accum_ids=ids, seen=seen,
                    on_round=_save_round)
                missing = list(dict.fromkeys(missing_prev + missing_new))
                work["ids"] = ids
                work["missing"] = missing
                work["bag_cursor"] = cursor
                work["updated"] = _stamp()
                save_work(run_id, work)
            else:
                missing = missing_prev
            _log(run_id, "%d tracking IDs found (%d bag(s) not in the store)"
                 % (len(ids), len(missing)))
            update_run(run_id, tracking_ids=len(ids),
                       missing_bags=len(missing),
                       missing_bags_list=(missing if len(missing) <= 500
                                          else []))

            # ── 2. prefix exclusion ─────────────────────────────────
            update_run(run_id, phase="filtering", step="Applying prefix filter")
            kept = list(work.get("kept") or [])
            hidden = int(work.get("hidden") or 0)
            if not kept and ids:
                kept, hidden = filter_tracking_ids(ids, cfg)
                work["kept"] = kept
                work["hidden"] = hidden
                work["updated"] = _stamp()
                save_work(run_id, work)
            elif kept:
                # ⚠️ RESUME-SAFE: rules abhi badle hue ho sakte hain -
                #    saved "kept" list me ab excluded IDs ho sakte hain.
                #    Unhe chunk banane se PEHLE hata do (exclusion
                #    queue build hone se pehle hi apply hoti hai).
                _keep2, _hid2 = filter_tracking_ids(kept, cfg)
                if len(_keep2) != len(kept):
                    hidden += max(0, len(kept) - len(_keep2))
                    kept = _keep2
                    work["kept"] = kept
                    work["hidden"] = hidden
                    work["updated"] = _stamp()
                    save_work(run_id, work)
            _log(run_id, "prefix filter: %d kept, %d hidden" % (len(kept), hidden))
            update_run(run_id, excluded=hidden, phase="bulk-search",
                       step="Bulk search")

            # ── 3. bulk search -> permanent asset ───────────────────
            if not kept:
                raise RuntimeError("every tracking ID was filtered out")
            # ⚠️ (09-Dec) BUG FIX: chunk size config se aata tha. Resume
            #    par admin ne chunk size badal diya (Hostinger har ~45
            #    min app restart karta hai - yahi resume path chalta
            #    hai) to `search_done` INDEX ab alag ID boundary par
            #    point karta -> poora block of tracking IDs SKIP ho
            #    jata (search bhi nahi, assign bhi nahi). Ab chunk size
            #    checkpoint me save hota hai - resume par wahi use hota.
            chunk = int(work.get("chunk") or cfg.get("chunk") or 1000)
            work["chunk"] = chunk
            chunks = [kept[i:i + chunk] for i in range(0, len(kept), chunk)]
            search_done = int(work.get("search_done") or 0)
            found = int(work.get("found") or 0)
            pins = working_pincodes(cfg)
            rows = list(work.get("rows") or [])
            row_pins = dict(work.get("row_pins") or {})
            # ⚠️ (09-Dec) all_pins - har tracking ID ka pincode (filter
            #    se pehle wala bhi). Manifest me "records" hamesha {}
            #    hota hai (chunked run me data part files me hota hai)
            #    -> run_rows/working_rows/pincode_summary ko pincode
            #    milta hi nahi tha -> filter galat chalta tha. Ye map
            #    exact pincode deta hai (bina RAM me 1 lakh record load
            #    kiye).
            all_pins = dict(work.get("all_pins") or {})
            for i in range(search_done, len(chunks)):
                ch = chunks[i]
                # ⚠️ (09-Dec) BUG FIX: pehle chunk fail hone par bhi
                #    `work["search_done"] = i + 1` likha jata tha -> wo
                #    chunk KABHI retry nahi hota (resume bhi uske aage
                #    se shuru hota tha) aur un 1000 IDs ka pincode ""
                #    reh jata tha -> pincode filter unhe CHUNK kar deta
                #    tha -> wo parcels PERMANENTLY gayab (assign bhi
                #    nahi hue, search bhi nahi hue).
                #    Ab: chunk fail -> chhote chunk me retry (3 baar),
                #    phir bhi fail -> search_done AAGE nahi badhata +
                #    run ruk jaata hai (resume se retry hoga).
                got = {}
                attempt = 0
                sub_chunk = chunk
                while not got and attempt < 3:
                    attempt += 1
                    try:
                        got = tms.multi_track(ch, chunk=sub_chunk, timeout=280,
                                              owner="advance-multi")
                    except Exception as e:
                        got = {}
                        _log(run_id, "bulk search chunk %d failed (try %d): %s"
                             % (i + 1, attempt, e))
                    if not got and sub_chunk > 50:
                        sub_chunk = max(50, sub_chunk // 2)
                        _log(run_id, "bulk search chunk %d retry with smaller "
                                     "chunk %d" % (i + 1, sub_chunk))
                if not got:
                    _fc = sorted(set((work.get("failed_chunks") or []) + [i]))
                    work["failed_chunks"] = _fc
                    work["updated"] = _stamp()
                    save_work(run_id, work)
                    update_run(run_id, status="error", phase="error",
                               step="Bulk search chunk %d/%d FAILED "
                                    "(resume se retry)" % (i + 1,
                                                           len(chunks)))
                    _log(run_id, "bulk search chunk %d/%d FAILED - run ruk "
                                 "gaya (IDs permanently skip nahi honge)"
                         % (i + 1, len(chunks)))
                    break
                try:
                    ingest.merge_shipments(got, store.DATA_DIR)
                except Exception as e:
                    _log(run_id, "store merge skipped: %s" % e)
                # records part file me (RAM me 1 lakh record nahi aate)
                save_asset_part(run_id, i, got)
                found += len(got)
                try:
                    store.clear_cache()
                except Exception:
                    pass
                # ── 4. pincode-wise filter (chunk by chunk) ──────────
                # Records ek chunk me hi RAM me rehte hain - 1 lakh
                # shipment ka pura data kabhi memory me nahi aata.
                missing_here = []
                for sid in ch:
                    pin = _pin_for(sid, (got or {}).get(sid) or {})
                    if not pin:
                        missing_here.append(sid)
                    all_pins[sid] = pin
                    if cfg.get("use_pincode_filter") and pins and pin not in pins:
                        continue
                    rows.append({"shipment_id": sid, "pincode": pin})
                    row_pins[sid] = pin
                if missing_here:
                    # TMS se data na aane wale IDs - report me dikhao
                    # (silently drop nahi karenge)
                    _mi = (work.get("missing_ids") or [])
                    _mi = (_mi + missing_here)[:5000]
                    work["missing_ids"] = _mi
                    _log(run_id, "chunk %d: %d ID ka data TMS se nahi aaya"
                         % (i + 1, len(missing_here)))
                work["rows"] = rows
                work["row_pins"] = row_pins
                work["all_pins"] = all_pins
                work["search_done"] = i + 1
                work["found"] = found
                work["updated"] = _stamp()
                save_work(run_id, work)
                update_run(run_id, found=found, working_count=len(rows),
                           step="Bulk search chunk %d/%d" % (i + 1, len(chunks)))
                progress(i + 1, len(chunks), "bulk search chunk %d/%d"
                         % (i + 1, len(chunks)))
                _log(run_id, "bulk search chunk %d/%d -> %d record(s), "
                             "%d working row(s)"
                     % (i + 1, len(chunks), len(got or {}), len(rows)))
            _log(run_id, "bulk search done - %d record(s)" % found)

            # permanent data asset (records part files me - RAM safe)
            save_asset_manifest(run_id, {
                "run_id": run_id, "created": _stamp(),
                "bags": (bags if len(bags) <= 5000 else []),
                "bags_total": len(bags),
                "tracking_ids": kept,
                # ⚠️ (09-Dec) exact pincode map - chunked run me "records"
                #    hamesha {} hota hai, isliye run_rows/working_rows/
                #    pincode_summary ko pincode milta hi nahi tha.
                "all_pins": all_pins,
                "records": {}, "count": found,
                "excluded": hidden,
            })
            _log(run_id, "data asset saved (%d record(s))" % found)
            update_run(run_id, found=found, asset=asset_path(run_id))

            # ── 4b. working data summary ────────────────────────────
            _log(run_id, "pincode filter -> %d working row(s) (%d serve pincode(s))"
                 % (len(rows), len(pins)))
            update_run(run_id, working_count=len(rows))

            if not rows:
                _log(run_id, "no rows left after the pincode filter")
                update_run(run_id, status="done", phase="done", step="done")
                clear_work(run_id)
                return {"run_id": run_id, "working": 0}

            # ── 5. single search (full customer record) ─────────────
            recs2 = {}
            if cfg.get("single_search"):
                update_run(run_id, phase="single-search", step="Single search")
                limit = int(cfg.get("single_limit") or 2000)
                sel = [r["shipment_id"] for r in rows][:limit]
                _log(run_id, "single search for %d tracking ID(s)" % len(sel))
                workers = int(cfg.get("workers") or 6)

                def prog(done, total, msg):
                    progress(done, total, "single search %s" % msg)

                recs2 = tms.track_many(sel, workers=workers, progress=prog,
                                       owner="advance-single-search")
                if recs2:
                    try:
                        ingest.merge_shipments(recs2, store.DATA_DIR)
                        store.clear_cache()
                    except Exception as e:
                        _log(run_id, "single search merge skipped: %s" % e)
                _log(run_id, "single search done - %d record(s)" % len(recs2))
                # customer pincode se working rows dobara filter
                refined = []
                for r in rows:
                    sid = r["shipment_id"]
                    pin = _pin_for(sid, {"delivery_pincode": row_pins.get(sid)})
                    if cfg.get("use_pincode_filter") and pins and pin not in pins:
                        continue
                    refined.append({"shipment_id": sid, "pincode": pin})
                if refined:
                    rows = refined
                    update_run(run_id, working_count=len(rows))
                    _log(run_id, "working rows refined with customer pincode -> %d"
                         % len(rows))

            # ── 6. automatic pincode-wise DP assignment + EQUAL call
            #       distribution among telecallers ─────────────────────
            update_run(run_id, phase="assigning", step="Assigning delivery boys")
            if cfg.get("auto_dp"):
                ar = assign_rows(rows, by="advance")
                _log(run_id, "assigned %d row(s) - pincode hits %d, fallback %d"
                     % (ar["assigned"], ar["pincode_hits"],
                        ar["missing_pincode"]))
                split = ar.get("tc_split") or {}
                if split:
                    _log(run_id, "calls equally distributed - %s"
                         % ", ".join("%s: %d" % (k, split[k])
                                     for k in sorted(split)))
                update_run(run_id, assigned=ar["assigned"],
                           tc_split=split, dp_split=ar.get("dp_split") or {})
            else:
                _log(run_id, "auto delivery-boy assignment is off")

            # ── 7. telecaller bridge numbers ────────────────────────
            if cfg.get("bridge_tc"):
                update_run(run_id, phase="bridge", step="Telecaller bridge number")
                bc = _run_bridges(run_id, rows, cfg, sides=("tc",))
                update_run(run_id, bridge_tc=bc.get("tc", 0))

            # ── 8. delivery-boy bridge numbers ──────────────────────
            if cfg.get("bridge_dp"):
                update_run(run_id, phase="bridge",
                           step="Delivery boy bridge number")
                bd = _run_bridges(run_id, rows, cfg, sides=("dp",))
                update_run(run_id, bridge_dp=bd.get("dp", 0))

            update_run(run_id, status="done", phase="done", step="done")
            _log(run_id, "run finished")
            clear_work(run_id)
            try:
                paths.trim_memory()
            except Exception:
                pass
            return {"run_id": run_id, "working": len(rows),
                    "found": found, "asset": asset_path(run_id)}
        except Exception as e:
            msg = "%s: %s" % (type(e).__name__, e)
            _log(run_id, "FAILED - " + msg)
            update_run(run_id, status="error", phase="error", error=msg)
            raise


# ── RESUME (app restart ke baad adhoora run) ─────────────────────────────
def resume_if_needed():
    """App restart (45 min) ke baad adhoora run checkpoint se continue karo.

    Bade bag lists (10k+) me run bahut lamba chalta hai - bina resume ke
    har restart par kaam shuru se hota.
    """
    rs = runs()
    pending = [(rid, rec) for rid, rec in rs.items()
               if (rec.get("status") or "") == "running"]
    if not pending:
        return {"ok": True, "skipped": True, "runs": 0}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    pending.sort(key=lambda kv: -(kv[1].get("created_ts") or 0))
    rid, rec = pending[0]
    bags = list(rec.get("bags") or [])
    if not bags:
        bags = read_bags_file(rid)
    if not bags:
        update_run(rid, status="paused", error="the bag ID list is missing")
        return {"ok": True, "skipped": True, "reason": "no bag list"}
    cfg = config()

    def work(progress):
        return _pipeline(rid, bags, cfg, progress)

    job_id = jobs.start(work, kind="advance", meta={"run_id": rid,
                                                    "bags": len(bags),
                                                    "resumed": True})
    update_run(rid, job_id=job_id, status="running")
    _log(rid, "run resumed after restart (checkpoint se continue)")
    return {"ok": True, "job_id": job_id, "run_id": rid, "bags": len(bags)}


def _run_bridges(run_id, rows, cfg, sides=("tc", "dp")):
    """Telecaller + delivery-boy bridge numbers (per side, per mobile).

    * Telecaller side: har telecaller ko uske assign hue calls ka bridge.
    * Delivery-boy side: har delivery boy ko uske route ka bridge
      (delivery boy route order me process hota hai).
    """
    out = {"tc": 0, "dp": 0, "tc_count": 0, "dp_count": 0}
    a = leads.assignments()
    # ── telecaller side ──
    if cfg.get("bridge_tc") and "tc" in sides:
        by_tc = {}
        for r in rows:
            rec = a.get(r["shipment_id"]) or {}
            tc = _norm_mobile(rec.get("tc"))
            if tc:
                by_tc.setdefault(tc, []).append(r["shipment_id"])
        for tc, ids in by_tc.items():
            update_run(run_id, step="Telecaller bridge number")
            _log(run_id, "telecaller bridge number for %s (%d IDs)"
                 % (tc, len(ids)))
            bm = tms.bridge_many(ids, phone=tc, timeout=120, workers=6,
                                 owner="advance-bridge-tc")
            good = sum(1 for rec in (bm or {}).values() if rec.get("bridge"))
            if good:
                set_bridges("tc", tc, bm)
            try:
                ingest.merge_bridge(bm, store.DATA_DIR)
            except Exception:
                pass
            out["tc"] += good
            out["tc_count"] += 1
        _log(run_id, "telecaller bridge numbers done - %d (across %d "
             "telecaller(s))" % (out["tc"], out["tc_count"]))
    # ── delivery boy side (per DP, route order) ──
    if cfg.get("bridge_dp") and "dp" in sides:
        by_dp = {}
        for r in rows:
            rec = a.get(r["shipment_id"]) or {}
            dp = _norm_mobile(rec.get("dp"))
            if dp:
                by_dp.setdefault(dp, []).append(r["shipment_id"])
        order = dp_route_order()
        dp_list = sorted(by_dp.keys(),
                         key=lambda m: (order.index(m) if m in order else 9999,
                                        m))
        for dp in dp_list:
            ids = by_dp[dp]
            update_run(run_id, step="Delivery boy bridge number")
            _log(run_id, "delivery-boy bridge number for %s (%d IDs)"
                 % (dp, len(ids)))
            bm = tms.bridge_many(ids, phone=dp, timeout=120, workers=6,
                                 owner="advance-bridge-dp")
            good = sum(1 for rec in (bm or {}).values() if rec.get("bridge"))
            if good:
                set_bridges("dp", dp, bm)
            try:
                ingest.merge_bridge(bm, store.DATA_DIR)
            except Exception:
                pass
            out["dp"] += good
            out["dp_count"] += 1
        _log(run_id, "delivery-boy bridge numbers done - %d (across %d "
             "delivery boy(s))" % (out["dp"], out["dp_count"]))
    return out


def _settings_phone():
    """Settings se bridge phone (telecaller mobile)."""
    try:
        s = _read(os.path.join(PRIVATE_DIR, "settings.json"), {}) or {}
        return s.get("bridge_phone") or ""
    except Exception:
        return ""


# ── DELIVERY HOOK (auto DP assign + bridges) ────────────────────────────
DELIVERED_STATES = ("delivered", "confirmed", "succeeded", "delivery_confirmed")
# Lead ke wapas open/retry hone wale statuses. In par assignment + retry
# queue dono refresh hote hain.
RETRY_ASSIGN_STATES = ("lead", "pending", "busy", "not_delivered", "blank")


def remove_bridge(mobile):
    """(19-Dec round-80) Staff ka bridge record DELETE (admin action).

    Dono sides (tc + dp) se hata deta hai. 5-min auto system record
    missing dekh kar USKE apne number se dobara bana dega.
    """
    mob = str(mobile or "").strip()
    if not mob:
        return {"ok": False, "error": "mobile required"}
    with _lock:
        d = bridge_sides()
        n = 0
        for side in SIDES:
            if ((d.get(side) or {}).pop(mob, None) is not None):
                n += 1
        d["updated"] = _stamp()
        _write(BRIDGE_FILE, d)
    return {"ok": True, "removed": n}


def auto_bridges_if_needed(max_staff=2, cap=300):
    """(18-Dec round-78) AUTOMATIC daily bridges - हर active staff के
    अपने number से, उसके assigned orders के लिए.

    USER RULE: "bridge number jiske bhi ban rahe hain vo uske number se
    banen - kisi or ke bridge number kisi or ko nahi Dene hai. Naye
    telecaller/delivery boy ROJ add honge - sab AUTOMATIC chahiye."

    * bridge record missing/expired (aaj ka nahi) + assigned orders
      ho to fetch (phone = USI ka number) - naya member / naya din /
      number badalne par sab AUTOMATIC.
    * max_staff per run (server load control) - 5-min scheduler har
      run me max 2 staff karta hai, agle run me agle 2.
    VPN off ho to skip (agla 5-min run try karega).
    """
    try:
        if not tms.vpn_ready():
            return {"ok": True, "skipped": "vpn not ready"}
    except Exception:
        return {"ok": True, "skipped": "vpn check failed"}
    mem = {}
    for m in (leads.team() or []):
        if m.get("active", True) is not False:
            mem[str(m.get("mobile") or "")] = m
    a = leads.assignments() or {}
    need = []
    for side in ("tc", "dp"):
        by_staff = {}
        for sid, rec in a.items():
            m = str((rec or {}).get(side) or "")
            if m in mem:
                by_staff.setdefault(m, []).append(sid)
        for mob, sids in sorted(by_staff.items()):
            rec = bridge_record(side, mob)
            if rec.get("bridge") and not rec.get("expired") \
                    and rec.get("date") == _today():
                continue          # aaj ka bridge already hai
            need.append((side, mob, sids[:cap]))
    out = {"ok": True, "checked": len(need), "fetched": {}}
    for side, mob, sids in need[:max_staff]:
        try:
            bm = tms.bridge_many(sids, phone=mob, timeout=90, workers=3,
                                 owner="auto-bridges-%s" % side)
            good = {s: r for s, r in (bm or {}).items() if r.get("bridge")}
            if good:
                set_bridges(side, mob, good)
                try:
                    ingest.merge_bridge(good, store.DATA_DIR)
                except Exception:
                    pass
            out["fetched"]["%s:%s" % (side, mob)] = len(good)
        except Exception as e:
            out["fetched"]["%s:%s" % (side, mob)] = "ERR %s" % str(e)[:60]
        time.sleep(2)
    return out


def on_status_changed(ids, status, by="system", actor_role=""):
    """Status change ke baad assignment + both-side bridges.

    * ``confirmed`` -> telecaller ne call confirm ki: order pincode/hub rule
      ke delivery boy ko jaata hai.
    * ``lead`` / ``pending`` -> lead wapas open: rules ke hisaab se DP + TC
      dobara assign, aur wahi lead retry queue me aa jaata hai.
    * ``busy`` / ``not_delivered`` -> current DP + current TC preserve; same
      lead retry hota hai.
    * ``blank`` -> status clear hua: current assignment preserve + missing
      assignment bhar do.
    * ``delivered`` -> DP ne deliver mark kiya.

    Assignment local hai aur TURANT hota hai, isliye app response ke baad
    lead already sahi queue me hota hai. Sirf bridge generation background
    me rehta hai.
    """
    st = str(status or "").strip().lower()
    ids = [str(i).strip() for i in (ids or []) if str(i).strip()]
    if not ids:
        return {"ok": True, "skipped": "no tracking IDs"}
    role = str(actor_role or "").strip().lower()
    # Assignment snapshot BEFORE pincode revalidation. pinwatch area mismatch
    # par DP hata sakta hai; BUSY / retry me acting DP ko isi snapshot se
    # restore karna hai.
    try:
        before = leads.assignments() or {}
    except Exception:
        before = {}
    dp_before = {sid: str((before.get(sid) or {}).get("dp") or "")
                 for sid in ids}
    tc_before = {sid: str((before.get(sid) or {}).get("tc") or "")
                 for sid in ids}

    # ⚠️ (10-Dec) PINCODE CHANGE CHECK - HAR status change par (cancel /
    #    update par pincode badal sakta hai). Agar naya pincode delivery
    #    boy ke area me nahi hai -> order us DP se HAT jata hai
    #    (telecaller chalti rehti hai).
    pin_chk = {}
    try:
        from core import pinwatch
        pin_chk = pinwatch.revalidate(ids, by=by, status=st)
    except Exception as e:
        pin_chk = {"ok": False,
                   "error": "%s: %s" % (type(e).__name__, str(e)[:160])}

    pref_dp = by if role in ("dp", "both") else ""
    pref_tc = by if role in ("tc", "both") else ""

    if st in RETRY_ASSIGN_STATES:
        assignment = assign_lead(
            ids, by=by or "lead-retry",
            force_dp=(st in ("lead", "pending")),
            preferred_dp=pref_dp, preferred_tc=pref_tc,
            preferred_dp_by_sid=dp_before,
            preferred_tc_by_sid=tc_before)
        return {"ok": True, "queued": 0, "status": st,
                "retry": True, "assignment": assignment,
                "pincode_check": pin_chk}

    # ``confirmed`` is the only delivery-flow state that may create or
    # change a delivery-boy assignment.  A parcel already marked
    # delivered must never be (re)assigned after the fact.
    if st != "confirmed":
        return {"ok": True, "skipped": "not an assignment status",
                "pincode_check": pin_chk}

    def work():
        try:
            ar = auto_assign_dp(ids, by=by, hub_first=True)
            cfg = config()
            if not (cfg.get("bridge_tc") or cfg.get("bridge_dp")):
                return
            a = leads.assignments()
            rows = []
            for sid in ids:
                rec = a.get(sid) or {}
                rows.append({"shipment_id": sid,
                             "pincode": _pin_for(sid),
                             "dp": rec.get("dp") or "",
                             "tc": rec.get("tc") or ""})
            _run_bridges("", rows, cfg)
        except Exception as e:
            print("[ADVANCE] delivery hook failed: %s" % e, flush=True)

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "queued": len(ids), "status": st,
            "pincode_check": pin_chk}


# ── SUMMARY (admin view) ─────────────────────────────────────────────────
def summary():
    rs = runs()
    cfg = config()
    latest = ""
    if rs:
        latest = sorted(rs.items(),
                        key=lambda kv: -(kv[1].get("created_ts") or 0))[0][0]
    try:
        area_sum = dpareas.summary()
    except Exception:
        area_sum = {"areas": [], "serve_pincodes": [], "serve_count": 0}
    return {
        "config": cfg,
        "runs": run_list(30),
        "latest": latest,
        "latest_run": run_info(latest) if latest else {},
        "bridges": bridge_table(),
        "assets": len([f for f in os.listdir(ASSET_DIR)
                       if f.endswith(".json")]) if os.path.isdir(ASSET_DIR) else 0,
        "pincodes": sorted(working_pincodes(cfg)),
        "dp_pincodes": sorted(pincode_dp_map().keys()),
        "areas": area_sum.get("areas") or [],
        "serve_pincodes": area_sum.get("serve_pincodes") or [],
        "serve_count": area_sum.get("serve_count") or 0,
        "dp_order": area_sum.get("order") or [],
    }
