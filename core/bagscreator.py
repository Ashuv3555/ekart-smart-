"""BAGS_CREATOR - Google Sheet tab "bags_creator" se bag IDs + bulk check.

USER INSTRUCTION (10-Dec, verbatim):
  "OR GOOGLE SHEET MAI SE BAGS IDS LE KAR SEARCH LAGANI HAI. AB TAB NAME
   'bags_creator'. BAG IDS RANGE 'B2 TO CX1000'. PR DHYAN RAHE B2 MAI BAG ID
   HAI KOI TO HI C2 TO CX2 TAK CHECK KRNA HAI - SAME B COLUMN PR APPLY KARNA
   HAI. OR 'bags_creator' TAB KO CHECK KRNE KE LIYE DASHBOARD PR BUTTON ADD
   KAR DENA JISME LIVE DIKHTA RAHE KITNI BAG ID HAI OR KITNI CHECK HO RAHI
   HAI KITNI CHECK HO GAI HAI"

TAB STRUCTURE (live read 10-Dec, 36 rows x 102 cols):
  row 1 : A1="HUB NAMES" | B1="BAG IDS"        <- headers
  row 2+: A=<hub name> | B..CX = bag IDs       <- 101 IDs per row
  range B2:CX1000  ->  35 rows x 101 = 3535 bag IDs (live count)

RULE (user ka):
  * B2 me ek bag ID hai -> C2..CX2 bhi SAME tarah check karne hain.
  * Har row ka column B (pehla ID) bhi same tarah check hota hai.
  => poore range B2:CX1000 ka HAR non-empty cell ek bag ID hai.
     (Header row 1 skip - usme "BAG IDS" likha hai.)

FLOW:
  1) sheet read - BACKGROUND thread + cached (har request par sheet NAHI,
     round-9 ka "one-time reference" rule yaha bhi nahi toota - bas counts
     live re-read hote hain, 2 min TTL ke saath)
  2) bulkbags.start(ids) - queue chalta hai (restart-safe, VPN off ho to
     pause ho jaata hai aur wapas aate hi chalta rehta hai)
  3) dashboard button par LIVE counts: total / checking / checked
"""
import json
import os
import re
import threading
import time

try:
    from core import bagdata, paths, leads, bulkbags, sq
    from core import isttime
except ImportError:                     # direct module import
    from . import bagdata, paths, leads, bulkbags, sq  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "bags_creator_state.json")

TAB = "bags_creator"
RANGE = "B2:CX1000"
MAX_ROWS = 1000          # row 2..1000
COL_FROM = 1             # index 1 = column B
COL_TO = 102             # index 101 = column CX (exclusive end = 102)
READ_TTL = 120           # 2 min - sheet read kitni der tak fresh maano

# bag ID shape: EDELDBR-2180105 / EDRKDEL-363749
ID_RE = re.compile(r"^[A-Za-z0-9]{2,}[-_][A-Za-z0-9\-]{3,}$")
PREFIX_RE = re.compile(r"^([A-Za-z0-9]+)[-_]")

_lock = threading.RLock()
_bg = {"running": False, "at": 0.0, "error": ""}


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
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def state():
    return _read(STATE_FILE, {})


def save_state(data):
    with _lock:
        data["_ts"] = time.time()
        data["updated"] = _stamp()
        return _write(STATE_FILE, data)


def _hub_key(hub, ids):
    """Hub ka naam - column A se, warna bag ID ka prefix (EDELDBR etc.)."""
    if hub:
        return hub
    for bid in (ids or []):
        m = PREFIX_RE.match(str(bid or ""))
        if m:
            return m.group(1)
    return "(no hub)"


# ── SHIPPED BAGS (jinse shipment aa chuki hai -> AUTO SKIP) ──────────────
# USER RULE (10-Dec): "jo IDs se shipment aa gyi hai vo bag IDs auto skip
# karni hai, pr jinse nahi aaya hai vo vapis check ho".
#
# Source: local bag dataset (bags.json / DB) + actual SQLite shipments rows.
# Bag metadata me shipment_ids list hona PROOF nahi hai - skip tabhi hoga
# jab linked shipment ID ka actual row `shipments` table me exist kare.
_SHIP_CACHE = {"at": 0.0, "ids": set(), "sig": None, "bags_mtime": None}
SHIP_TTL = 60.0


def shipped_bag_ids(force=False):
    """Bag IDs jinse ACTUAL shipment rows aa chuki hain (upper-case set)."""
    now = time.time()
    bags_path = os.path.join(paths.DATA_DIR, "bags.json")
    try:
        bags_mtime = os.path.getmtime(bags_path)
    except Exception:
        bags_mtime = None
    try:
        data_ver = sq.data_version()
    except Exception:
        data_ver = -1
    sig = (data_ver, bags_mtime)
    if (not force and _SHIP_CACHE.get("sig") == sig
            and (now - _SHIP_CACHE["at"]) < SHIP_TTL):
        return _SHIP_CACHE["ids"]
    out = set()
    try:
        from core import store
        # bags.json externally merge hota hai; in-process state stale ho
        # sakta hai. File mtime change hui ho to metadata reload karo.
        if bags_mtime is not None and \
                _SHIP_CACHE.get("bags_mtime") not in (None, bags_mtime):
            store.load(force=True)
        else:
            store.load()
        bags, _idx = store.bag_dataset()

        # Shipment ID -> linked bag IDs. Original + upper-case key dono
        # rakhte hain taaki mixed-case bag metadata bhi match ho sake.
        sid_to_bags = {}
        bag_links = {}
        for b in (bags or []):
            if not isinstance(b, dict):
                continue
            bid = str(b.get("bag_tracking_id") or b.get("bag_id") or "").strip()
            if not bid:
                continue
            links = []
            for raw_sid in bagdata.shipment_ids(b):
                sid = str(raw_sid or "").strip()
                if not sid:
                    continue
                links.append(sid)
                sid_to_bags.setdefault(sid, []).append(bid.upper())
                sid_to_bags.setdefault(sid.upper(), []).append(bid.upper())
            if links:
                bag_links[bid.upper()] = links

        # Sirf SQLite shipments table me maujood rows count honge.
        present = set(sq.shipment_ids_in_ci(sid_to_bags.keys()))
        present_upper = {str(sid or "").strip().upper() for sid in present}

        # Auto-skip is allowed only when EVERY non-excluded linked tracking
        # ID is present.  If one linked shipment is still missing, the bag
        # must remain in the search queue so that remaining IDs are fetched.
        for bid, links in bag_links.items():
            visible = []
            excluded = 0
            for sid in links:
                try:
                    hidden = store.is_shipment_excluded(sid)
                except Exception:
                    hidden = True
                if hidden:
                    excluded += 1
                else:
                    visible.append(sid)
            if links and excluded == len(links):
                # Every linked ID is excluded; there is nothing safe to
                # queue for this bag, so skipping it is safe.
                out.add(bid)
                continue
            if not visible:
                continue
            if all(str(sid or "").strip().upper() in present_upper
                   for sid in visible):
                out.add(bid)
    except Exception:
        # Verification failure => safe fail-open: kisi bag ko skip mat karo.
        out = set()
    _SHIP_CACHE["ids"] = out
    _SHIP_CACHE["at"] = now
    _SHIP_CACHE["sig"] = sig
    _SHIP_CACHE["bags_mtime"] = bags_mtime
    return out


def _split_shipped(ids):
    """(skip_ids, todo_ids) - jinki shipments aa chuki hain vs nahi."""
    shipped = shipped_bag_ids()
    skip, todo = [], []
    for i in (ids or []):
        if str(i or "").strip().upper() in shipped:
            skip.append(i)
        else:
            todo.append(i)
    return skip, todo


# ── SHEET READ ─────────────────────────────────────────────────────────────
def read_sheet(timeout=25):
    """Range B2:CX1000 padho -> {"ok", "rows":[{hub, ids}]}."""
    if not leads.sheet_available():
        return {"ok": False, "error": "Sheet credentials missing"}
    try:
        if leads.sheet_down():
            return {"ok": False,
                    "error": "Google Sheet read degraded/down (thoda der "
                             "baad try karein)"}
    except Exception:
        pass
    try:
        sh = leads._sheet(timeout=timeout)
        ws = sh.worksheet(TAB)
    except Exception as e:
        return {"ok": False,
                "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    try:
        vals = ws.get_all_values()
    except Exception as e:
        return {"ok": False,
                "error": "%s: %s" % (type(e).__name__, str(e)[:160])}
    # ⚠️ successful read = sheet OK hai (circuit breaker reset)
    try:
        leads._note_sheet_ok()
    except Exception:
        pass
    rows = []
    for ri, row in enumerate(vals):
        if ri == 0:
            continue                      # header row (HUB NAMES / BAG IDS)
        if ri >= MAX_ROWS:
            break
        hub = (row[0] or "").strip() if row else ""
        ids = []
        for ci in range(COL_FROM, COL_TO):
            v = (row[ci] or "").strip() if ci < len(row) else ""
            if not v or not ID_RE.match(v):
                continue
            ids.append(v)
        if ids:
            rows.append({"hub": hub, "ids": ids})
    return {"ok": True, "rows": rows}


def _refresh_now(timeout=25):
    """Sheet read + state me save (blocking)."""
    res = read_sheet(timeout=timeout)
    st = state()
    if not res.get("ok"):
        st["sheet_error"] = res.get("error") or "sheet read failed"
        st["sheet_error_at"] = _stamp()
        save_state(st)
        return {"ok": False, "error": st["sheet_error"]}
    rows = res.get("rows") or []
    ids = []
    hubs = {}
    seen = set()
    cells = 0
    for r in rows:
        rids = r.get("ids") or []
        hub = _hub_key(r.get("hub"), rids)
        h = hubs.setdefault(hub, {"hub": hub, "name": r.get("hub") or "",
                                  "ids": [], "total": 0})
        for bid in rids:
            cells += 1
            if bid in seen:
                continue
            seen.add(bid)
            ids.append(bid)
            h["ids"].append(bid)
            h["total"] += 1
    st["sheet_read_at"] = _stamp()
    st["sheet_total"] = len(ids)
    # ⚠️ raw cells (duplicate IDs included) - sheet me kitne bag ID cells hain
    st["sheet_cells"] = cells
    st["sheet_rows"] = len(rows)
    st["sheet_error"] = ""
    st["sheet_error_at"] = ""
    st["ids"] = ids
    st["hubs"] = sorted(hubs.values(), key=lambda x: str(x["hub"]))
    save_state(st)
    return {"ok": True, "total": len(ids), "cells": cells, "rows": len(rows),
            "hubs": len(hubs), "sheet_read_at": st["sheet_read_at"]}


def refresh_background(timeout=25):
    """Sheet read BACKGROUND me (dashboard turant load ho, sheet baad me)."""
    with _lock:
        if _bg["running"]:
            return False
        _bg["running"] = True
        _bg["at"] = time.time()
        _bg["error"] = ""

    def work():
        try:
            _refresh_now(timeout=timeout)
        except Exception as e:
            _bg["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
        finally:
            with _lock:
                _bg["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return True


# ── AUTO RECHECK LOOP (12-Dec) ────────────────────────────────────────────
# USER RULE (12-Dec, verbatim):
#   "BAGS_CREATOR - GOOGLE SHEET BAG IDS - google sheet mai jitni bag ids
#    hai vo baar baar recheck karni hai pr tab tak karni hai jab tak usme
#    se koi data na mile, dashboard pr jo button hai start checking uspe
#    jab bhi click krunga mai toh apne aap saari ids check ho jaye"
#
# => Sheet ke SAARE bag IDs har round me TMS se check hote hain.
#    Jin IDs se abhi tak koi DATA (shipment) nahi aaya, unhe NEXT round me
#    dobara poochha jaata hai - jab tak SAARE IDs ka data na aa jaaye.
#    "Start checking" dabate hi loop ON ho jaata hai - user ko dobara
#    kuch dabane ki zaroorat NAHI padti.
#
# Round ka target = sheet IDs MINUS shipped (jinse shipment aa chuki hai
# wo auto-skip rehte hain - 10-Dec ka rule).
#
# Safety:
#   * loop ka state state file me DURABLE hai (app restart ke baad bhi
#     chalta rehta hai)
#   * round ke beech backoff (VPN/TMS ko zyada load nahi)
#   * max-rounds safety (infinite loop nahi)
#   * "Stop auto-recheck" button se admin band kar sakta hai
RECHECK_TICK = 20                    # supervisor tick (seconds)
RECHECK_DELAY = [60, 90, 120, 180, 240, 300, 360, 480]   # round ke beech backoff (seconds) - faster (round-82)
RECHECK_MAX_ROUNDS = 500
# ⚠️ USER RULE (12-Dec): "koi round 10 minute se jada mat lagao"
#    Ek round 10 min se zyada na chale - 10 min poora hone par job rok
#    diya jata hai (data saved rehta hai) aur agla round shuru hota hai.
#
# ⚠️ (13-Dec round-28) USER RULE: "check karne ka time main apne hisaab se
#    change kar saku" - ab round ka time DASHBOARD se configurable hai
#    (settings: bc_round_minutes / bc_gap_minutes). Neeche wala 600 sirf
#    DEFAULT hai jab user ne kuch set nahi kiya.
RECHECK_ROUND_MAX_SEC = 600

_SUP = {"thread": None, "running": False}


def _round_minutes():
    """Har round ka MAX time (minutes) - user dashboard se set karta hai.

    Default 10 min. Range 1..240 min. settings.json key:
    ``bc_round_minutes`` (ya env EKART_BC_ROUND_MINUTES).
    """
    try:
        from core import settings
        raw = str(settings.get("bc_round_minutes", "") or "").strip()
        if not raw:
            return 10
        n = int(float(raw))
    except Exception:
        return 10
    return max(1, min(n, 240))


def _gap_minutes():
    """Round ke beech ka WAIT (minutes) - 0/empty = auto ladder.

    Auto ladder (round-26 lane-starvation fix): round 1 -> 2 min,
    2 -> 5 min, 3 -> 10 min, 4+ -> 15 min. User custom gap set kare to
    WO har round ke beech use hota hai. Range 0..720 min.
    """
    try:
        from core import settings
        raw = str(settings.get("bc_gap_minutes", "") or "").strip()
        if not raw:
            return 0
        n = int(float(raw))
    except Exception:
        return 0
    return max(0, min(n, 720))


def _round_budget_sec():
    """Round budget seconds (user setting se)."""
    return _round_minutes() * 60


def _recheck_delay(round_n):
    """Round ke beech ka backoff (dheere-dheere zyada).

    ⚠️ (13-Dec round-28) User ne `bc_gap_minutes` set kiya hai to WAHI gap
    har round ke baad use hota hai (auto ladder ki jagah).
    """
    g = _gap_minutes()
    if g > 0:
        return g * 60
    i = max(0, int(round_n or 1) - 1)
    if i < len(RECHECK_DELAY):
        return RECHECK_DELAY[i]
    return RECHECK_DELAY[-1]


def remaining_ids(st=None):
    """Sheet ke bag IDs jinse ABHI tak koi shipment data nahi aaya.

    Ye hi recheck ka target hai (jinse shipment aa chuki hai - wo
    auto-skip hote hain, 10-Dec ka rule).
    """
    st = st if st is not None else state()
    ids = st.get("ids") or []
    if not ids:
        return []
    shipped = shipped_bag_ids()
    return [i for i in ids
            if str(i or "").strip().upper() not in shipped]


def _round_left(st=None):
    """Is round me kitne second bache (user-set round budget).

    Sirf ACTIVE kaam count hota hai - job paused (VPN OFF) hai to clock
    ruk jaata hai, warna fake round churn hoga.
    """
    st = st if st is not None else state()
    ep = float(st.get("recheck_round_epoch") or 0)
    active = float(st.get("recheck_round_active_sec") or 0)
    if ep:
        active += max(0.0, time.time() - ep)
    left = int(_round_budget_sec() - active)
    return left if left > 0 else 0


def start_recheck_loop(reason="manual"):
    """Auto-recheck loop ON (durable) + supervisor thread start."""
    st = state()
    st["recheck_active"] = True
    st["recheck_reason"] = reason
    st["recheck_started_at"] = _stamp()
    st["recheck_stopped_at"] = ""
    st["recheck_message"] = "auto-recheck chal raha hai"
    save_state(st)
    ensure_supervisor()
    return {"ok": True, "active": True, "reason": reason}


def stop_recheck_loop(reason="admin"):
    """Auto-recheck loop BAND (admin ke button se)."""
    st = state()
    st["recheck_active"] = False
    st["recheck_stopped_at"] = _stamp()
    st["recheck_reason"] = reason
    st["recheck_message"] = "auto-recheck band hai"
    save_state(st)
    return {"ok": True, "active": False, "reason": reason}


def ensure_supervisor():
    """Supervisor thread ON karo (agar pehle se chal raha hai to no-op)."""
    with _lock:
        t = _SUP.get("thread")
        if t is not None and t.is_alive():
            return False
        t = threading.Thread(target=_supervisor_loop, daemon=True,
                             name="bags-creator-recheck")
        _SUP["thread"] = t
        t.start()
        return True


def resume_if_needed():
    """App boot: agar loop ON tha to supervisor wapas chalao."""
    st = state()
    if not st.get("recheck_active"):
        return {"ok": True, "skipped": True, "reason": "not active"}
    started = ensure_supervisor()
    print("[BAGS-CREATOR] auto-recheck supervisor resumed (round %s, "
          "%s IDs bina data)" % (st.get("recheck_round") or 0,
                                 st.get("recheck_remaining") or 0), flush=True)
    return {"ok": True, "started": started}


def _supervisor_loop():
    """Supervisor - har tick par state dekho + round chalu karo."""
    while True:
        time.sleep(RECHECK_TICK)
        try:
            _supervisor_tick()
        except Exception as e:
            print("[BAGS-CREATOR] recheck tick failed: %s: %s"
                  % (type(e).__name__, e), flush=True)


def _supervisor_tick(force=False, todo=None, active=None):
    """Ek supervisor step - zaroorat ho to agla round start karo.

    `todo`  = target IDs (diye gaye to dobara compute nahi hote)
    `active` = loop ON hai ya nahi (None = state file se padho)
    """
    st = state()
    if active is None and not st.get("recheck_active"):
        return {"ok": True, "skipped": "not active"}
    # 1) sheet fresh nahi hai to pehle refresh (next tick me kaam hoga)
    age = time.time() - float(st.get("_ts") or 0)
    if age > READ_TTL and not force:
        refresh_background()
        return {"ok": True, "skipped": "sheet refresh"}
    ids = st.get("ids") or []
    if not ids:
        return {"ok": True, "skipped": "no sheet ids"}
    # 2) target - jin IDs ka abhi tak data nahi aaya
    if todo is None:
        todo = remaining_ids(st)
    else:
        todo = list(todo)
    st = state()
    st["recheck_remaining"] = len(todo)
    if not todo:
        st["recheck_active"] = False
        st["recheck_done_at"] = _stamp()
        st["recheck_message"] = "sab %d bag ID ka data aa gaya - recheck " \
                                "band" % len(ids)
        save_state(st)
        print("[BAGS-CREATOR] auto-recheck complete - all %d sheet bag IDs "
              "have data" % len(ids), flush=True)
        return {"ok": True, "done": True, "remaining": 0}
    # 3) koi bulk job chal raha hai? (running/paused - uska wait karo)
    try:
        bs = bulkbags.status()
    except Exception:
        bs = {}
    jstatus = str(bs.get("status") or "")
    now = time.time()
    # ── 3a) ROUND BUDGET (user rule 12-Dec: "koi round 10 minute se jada
    #    mat lagao") - 10 min poora hone par job rok do + naya round.
    #    Jo data fetch ho chuka hai wo saved hai (found/missing files +
    #    bags merged) - bas agle round me baaki IDs check honge.
    r_epoch = float(st.get("recheck_round_epoch") or 0)
    r_active = float(st.get("recheck_round_active_sec") or 0)
    our_recheck = bool(bs.get("recheck"))
    if our_recheck and jstatus == "running":
        # job ACTIVE hai - budget clock chalu
        # (queued round ka clock tab se chalta hai jab wo actually chale)
        if not r_epoch:
            st = state()
            st["recheck_round_epoch"] = time.time()
            save_state(st)
            r_epoch = float(st.get("recheck_round_epoch") or 0)
        active = r_active + max(0.0, now - r_epoch)
    else:
        # job paused (VPN OFF / relay down) - clock BAND karo. Us time
        # me koi data aa hi nahi sakta - use count karna galat hoga
        # ( warna har 10 min par fake round churn hoga).
        if r_epoch:
            st = state()
            r_active = float(st.get("recheck_round_active_sec") or 0) + \
                max(0.0, now - r_epoch)
            st["recheck_round_active_sec"] = r_active
            st["recheck_round_epoch"] = 0
            save_state(st)
        active = r_active
    if (our_recheck and jstatus == "running"
            and active >= _round_budget_sec()):
        try:
            bulkbags.cancel()
        except Exception as e:
            print("[BAGS-CREATOR] round budget cancel failed: %s"
                  % e, flush=True)
        st = state()
        st["recheck_round_timed_out"] = True
        st["recheck_round_epoch"] = 0
        st["recheck_round_active_sec"] = 0
        # ⚠️ (12-Dec round-26) BACKOFF ZAROORI: pehle yahan `recheck_next_at
        #    = 0` hota tha -> backoff ZERO ho jata tha -> naya round 15 SECOND
        #    baad shuru ho jata tha -> relay lane HAMESHA saturated rehta
        #    tha (round 29 -> 30 -> 31 back-to-back) -> baaki sab job
        #    (status refresh / bridge / pull) LANE_BUSY hokar "data nahi
        #    aa raha" dikha raha tha. Ab proper delay rakhte hain
        #    (round 1-2: 2-5 min, aage 10-15 min; user custom gap set kare
        #    to wo).
        _rd = _recheck_delay(int(st.get("recheck_round") or 0))
        st["recheck_next_at"] = time.time() + _rd
        st["recheck_timed_out_rounds"] = (
            int(st.get("recheck_timed_out_rounds") or 0) + 1)
        st["recheck_message"] = (
            "round %d ka %d-minute budget khatam - %d min baad naya round "
            "start hoga" % (int(st.get("recheck_round") or 0),
                            _round_minutes(),
                            int(_rd // 60)))
        save_state(st)
        print("[BAGS-CREATOR] auto-recheck round budget (%d min) khatam "
              "- job rok do, naya round %d min baad chalega" % (
                  _round_minutes(), int(_rd // 60)), flush=True)
        return {"ok": True, "skipped": "round budget"}
    if jstatus in ("running", "paused"):
        stopped = bool(bs.get("admin_stopped"))
        jerr = str(bs.get("error") or "")
        cancelled = ("cancelled by admin" in jerr or
                     "stopped by the admin" in jerr)
        timed_out = bool(st.get("recheck_round_timed_out"))
        # ye hamara job hai? (current list sheet IDs ka subset)
        try:
            cur = bulkbags._read_lines(bulkbags.IDS_FILE)
        except Exception:
            cur = []
        our = bool(cur) and bool(ids) and set(cur).issubset(set(ids))
        if jstatus == "paused" and (stopped or cancelled) and not timed_out:
            # admin ne Stop dabaya tha (ya cancel hua). "Start checking"
            # click par job wapas chalna chahiye ( warna click kuch nahi
            # karta aur loop hamesha "busy" dikhta rahega).
            if our:
                try:
                    bulkbags.resume()
                    st = state()
                    st["recheck_message"] = "puraana job resume kar diya"
                    save_state(st)
                    print("[BAGS-CREATOR] auto-recheck - paused job resumed",
                          flush=True)
                    return {"ok": True, "resumed": True}
                except Exception as e:
                    print("[BAGS-CREATOR] resume failed: %s: %s"
                          % (type(e).__name__, e), flush=True)
            # doosra job admin-stopped tha - hamari round start kar sakte hain
        elif jstatus == "paused" and timed_out:
            # ⚠️ (12-Dec round-23 BUG FIX): round BUDGET khatam hone par
            #    humne job cancel kiya tha (status = paused + "cancelled by
            #    admin"). Pehle yahan supervisor WAIT kar raha tha - job
            #    hamesha paused rehta -> NAYA round kabhi start hi nahi hota
            #    (loop deadlock!). Ab: purana job band ho gaya to NAYA
            #    round start karo (waise hi jaise user rule me hai - 10 min
            #    ka ek round, phir agla round apne aap).
            if bs.get("running"):
                # purana thread abhi wind-down me hai - ek do tick wait
                st = state()
                st["recheck_waiting_for_job"] = True
                st["recheck_job_status"] = jstatus
                save_state(st)
                return {"ok": True, "skipped": "old round winding down"}
            print("[BAGS-CREATOR] auto-recheck - budget ke baad naya round "
                  "start ho raha hai", flush=True)
        else:
            st = state()
            st["recheck_waiting_for_job"] = True
            st["recheck_job_status"] = jstatus
            save_state(st)
            return {"ok": True, "skipped": "bulk job %s" % jstatus}
    st = state()
    st["recheck_waiting_for_job"] = False
    # 4) backoff (round ke beech wait)
    now = time.time()
    nxt = float(st.get("recheck_next_at") or 0)
    if (not force) and now < nxt:
        return {"ok": True, "skipped": "backoff"}
    # 5) max-rounds safety
    round_n = int(st.get("recheck_round") or 0) + 1
    if round_n > RECHECK_MAX_ROUNDS:
        st["recheck_active"] = False
        st["recheck_message"] = "max recheck rounds (%d) ho gaye" \
                                % RECHECK_MAX_ROUNDS
        save_state(st)
        print("[BAGS-CREATOR] auto-recheck stopped - max rounds reached",
              flush=True)
        return {"ok": True, "skipped": "max rounds"}
    # 6) round start - SAARE pending IDs (recheck=True: known-missing
    #    bhi dobara poochhe jate hain)
    with_ships = bool(st.get("recheck_with_shipments", True))
    with_det = bool(st.get("recheck_with_detail", False))
    try:
        r = bulkbags.start(todo, with_shipments=with_ships,
                            with_detail=with_det, recheck=True)
    except Exception as e:
        st["recheck_message"] = "%s: %s" % (type(e).__name__, e)
        save_state(st)
        return {"ok": False, "error": str(e)}
    st = state()
    st["recheck_round"] = round_n
    st["recheck_rounds_done"] = int(st.get("recheck_rounds_done") or 0) + 1
    st["recheck_remaining"] = len(todo)
    st["recheck_last_ids"] = len(todo)
    st["recheck_last_started_at"] = _stamp()
    st["recheck_next_at"] = now + _recheck_delay(round_n)
    st["recheck_job_id"] = r.get("job_id") or ""
    st["recheck_queued"] = bool(r.get("queued"))
    # ⚠️ (12-Dec) per-round budget - is round ka deadline (user-set).
    #    Budget poora hote hi job rok diya jayega + naya round start.
    #    (Queued round ka clock tab se shuru hoga jab wo actually chale)
    if r.get("queued"):
        st["recheck_round_epoch"] = 0
    else:
        st["recheck_round_epoch"] = time.time()
    st["recheck_round_active_sec"] = 0
    st["recheck_round_max_sec"] = _round_budget_sec()
    st["recheck_round_timed_out"] = False
    st["recheck_message"] = "round %d chal raha hai (%d min max) - %d bag " \
                            "ID dobara check ho rahe hain" % (
                                round_n, _round_minutes(),
                                len(todo))
    save_state(st)
    print("[BAGS-CREATOR] auto-recheck round %d start - %d IDs (%s)"
          % (round_n, len(todo), r.get("queued") and "queued" or "running"),
          flush=True)
    return {"ok": True, "round": round_n, "ids": len(todo),
            "queued": bool(r.get("queued")), "bulk": r}


# ── STATUS (dashboard ke live counts) ─────────────────────────────────────
def _checked_sets():
    found = set()
    missing = set()
    try:
        found = set(x for x in bulkbags._read_lines(bulkbags.FOUND_FILE) if x)
        missing = set(x for x in bulkbags._read_lines(bulkbags.MISSING_FILE)
                      if x)
    except Exception:
        pass
    return found, missing


def _current_job_ids():
    """Bulkbags ka ABHI chal raha list (IDs)."""
    try:
        return bulkbags._read_lines(bulkbags.IDS_FILE)
    except Exception:
        return []


def status(refresh=True):
    """Dashboard ke liye live counts.

    ⚠️ Counts SIRF bags_creator ke apne bag IDs ke hain - bulk bags ka
    daily/other job (5000 IDs/day) ka progress yahan MIX nahi hona chahiye.
    """
    st = state()
    age = time.time() - float(st.get("_ts") or 0)
    if refresh and (not st.get("sheet_read_at") or age > READ_TTL):
        refresh_background()
    try:
        bs = bulkbags.status()
    except Exception as e:
        bs = {"error": str(e)[:120]}
    found, missing = _checked_sets()
    ids = st.get("ids") or []
    idset = set(ids)
    # ── jin bag IDs ki shipments aa chuki hain -> auto SKIP ────────────
    shipped = shipped_bag_ids()
    sh_ids = set(i for i in idset if str(i).strip().upper() in shipped)
    todo_ids = idset - sh_ids
    # ── sirf apne IDs ke against counts ────────────────────────────────
    f_ids = idset & found
    m_ids = idset & missing
    ck_ids = f_ids | m_ids
    hubs = []
    for h in (st.get("hubs") or []):
        hids = h.get("ids") or []
        tot = int(h.get("total") or len(hids))
        ck = sum(1 for x in hids if x in ck_ids)
        fb = sum(1 for x in hids if x in f_ids)
        ms = sum(1 for x in hids if x in m_ids)
        sh = sum(1 for x in hids if x in sh_ids)
        # ⚠️ pending = jinhe abhi BHI check karna hai:
        #    (total - already-shipped - checked-but-not-shipped)
        ck_nonship = sum(1 for x in hids if x in ck_ids and x not in sh_ids)
        hubs.append({"hub": h.get("hub") or "", "name": h.get("name") or "",
                     "total": tot, "checked": ck, "found": fb,
                     "missing": ms, "pending": max(0, tot - sh - ck_nonship),
                     "shipped": sh, "todo": max(0, tot - sh)})
    total = int(st.get("sheet_total") or 0)
    # ── checking: sirf tab jab current bulk job BAGS_CREATOR ka hai ────
    cur_ids = _current_job_ids()
    # ⚠️ round-15: ab job SIRF "to_check" (jinse shipment nahi aayi) IDs
    #    par chalta hai - to cur_ids idset ka SUBSET hota hai.
    our_job = bool(cur_ids) and bool(idset) and set(cur_ids).issubset(idset)
    job_total = len(cur_ids) if our_job else 0
    done = int(bs.get("done") or 0) if our_job else len(ck_ids)
    if our_job:
        # job chal raha hai -> counters job ke (progress real-time)
        found_n = int(bs.get("found") or 0)
        missing_n = int(bs.get("missing") or 0)
    else:
        found_n = len(f_ids)
        missing_n = len(m_ids)
    return {
        "ok": True,
        "tab": TAB,
        "range": RANGE,
        "sheet_total": total,
        "sheet_cells": int(st.get("sheet_cells") or total),
        "sheet_rows": int(st.get("sheet_rows") or 0),
        "hub_count": len(hubs),
        "hubs": hubs,
        "sheet_read_at": st.get("sheet_read_at") or "",
        "sheet_error": st.get("sheet_error") or "",
        "sheet_error_at": st.get("sheet_error_at") or "",
        "reading": bool(_bg["running"]),
        "job_total": job_total,
        "checked": done,
        "checking": max(0, job_total - done),
        "found": found_n,
        "missing": missing_n,
        # ── AUTO SKIP stats (jinse shipment aa chuki hai) ───────────────
        "shipped": len(sh_ids),
        "to_check": len(todo_ids),
        "skipped_shipped": len(sh_ids),
        # ── AUTO RECHECK loop (12-Dec) ─────────────────────────────────
        # "jab tak kisi ID ka data na mile, dobara check karo"
        "recheck_active": bool(st.get("recheck_active")),
        "recheck_round": int(st.get("recheck_round") or 0),
        "rounds_done": int(st.get("recheck_rounds_done") or 0),
        "remaining_no_data": len(todo_ids),
        "recheck_remaining": int(st.get("recheck_remaining") or len(todo_ids)),
        "recheck_next_at": st.get("recheck_next_at") or "",
        "recheck_message": st.get("recheck_message") or "",
        "recheck_waiting_for_job": bool(st.get("recheck_waiting_for_job")),
        "recheck_job_status": st.get("recheck_job_status") or "",
        "recheck_job_error": (str(bs.get("error") or "")
                              if (st.get("recheck_waiting_for_job")
                                  or bs.get("status") == "paused") else ""),
        "recheck_started_at": st.get("recheck_started_at") or "",
        "recheck_last_started_at": st.get("recheck_last_started_at") or "",
        "recheck_done_at": st.get("recheck_done_at") or "",
        # ⚠️ (12-Dec) per-round budget (13-Dec: user-configurable)
        "recheck_round_max_sec": int(st.get("recheck_round_max_sec")
                                     or _round_budget_sec()),
        "recheck_round_left_sec": _round_left(st),
        # ⚠️ (13-Dec round-28) config jo dashboard se badli ja sakti hai
        "round_minutes": _round_minutes(),
        "gap_minutes": _gap_minutes(),
        "recheck_round_timed_out": bool(st.get("recheck_round_timed_out")),
        "recheck_timed_out_rounds": int(st.get("recheck_timed_out_rounds")
                                        or 0),
        "errors": int(bs.get("errors") or 0) if our_job else 0,
        "ship_total": int(bs.get("ship_total") or 0) if our_job else 0,
        "ship_done": int(bs.get("ship_done") or 0) if our_job else 0,
        "ship_found": int(bs.get("ship_found") or 0) if our_job else 0,
        "running": bool(bs.get("running")) and our_job,
        "status": (bs.get("status") or "idle") if our_job else "idle",
        "phase": (bs.get("phase") or "") if our_job else "",
        "queued": bool(bs.get("next_total")),
        "other_job_running": bool(bs.get("running")) and not our_job,
        "started_at": st.get("started_at") or "",
    }


# ── START (sheet se IDs lekar bulk search) ────────────────────────────────
def start(with_shipments=True, with_detail=False, timeout=25):
    """Sheet se bag IDs padho + bulk search start (background queue).

    ⚠️ USER RULE (10-Dec): "jo IDs se shipment aa gyi hai vo bag IDs auto
    skip karni hai, pr jinse nahi aaya hai vo vapis check ho".
    => Jo bag IDs ke linked shipments ke ACTUAL rows local shipment store
       me hain, unhe SKIP kar dete hain. Sirf metadata me shipment_ids
       hone par skip nahi hota - actual row na ho to bag dobara check hota
       hai.

    ⚠️ USER RULE (12-Dec): "google sheet mai jitni bag ids hai vo baar baar
    recheck karni hai pr tab tak karni hai jab tak usme se koi data na
    mile ... start checking dabate hi apne aap saari ids check ho jaye".
    => Yahan se AUTO-RECHECK LOOP ON hota hai: SAARE sheet IDs check hote
       hain, aur jinse data nahi aaya unhe next round me dobara poochha
       jaata hai - jab tak kisi ID ka data na mile. User ko dobara button
       dabane ki zaroorat NAHI padti.
    """
    res = _refresh_now(timeout=timeout)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "sheet read failed"}
    st = state()
    ids = st.get("ids") or []
    if not ids:
        return {"ok": False,
                "error": "bags_creator tab me koi bag ID nahi mila "
                         "(range %s check karo)" % RANGE}
    skip_ids, todo_ids = _split_shipped(ids)
    if not todo_ids:
        st["last_skip_shipped"] = len(skip_ids)
        st["last_to_check"] = 0
        st["last_started_at"] = _stamp()
        # sab ka data aa gaya - loop band (kuch karne ko nahi bacha)
        st["recheck_active"] = False
        st["recheck_remaining"] = 0
        st["recheck_done_at"] = _stamp()
        st["recheck_message"] = "sab %d bag ID ka data aa chuka hai" \
                                % len(ids)
        save_state(st)
        return {"ok": True, "started": False, "total": len(ids),
                "skipped_shipped": len(skip_ids), "to_check": 0,
                "recheck_active": False,
                "message": "Sab %d bag ID ki shipments aa chuki hain - "
                           "dobara check karne ko kuch nahi bacha."
                           % len(skip_ids)}
    # ── auto-recheck loop ON (durable) + supervisor thread ──────────────
    st["recheck_active"] = True
    st["recheck_reason"] = "start checking clicked"
    st["recheck_started_at"] = st.get("recheck_started_at") or _stamp()
    st["recheck_remaining"] = len(todo_ids)
    st["recheck_with_shipments"] = bool(with_shipments)
    st["recheck_with_detail"] = bool(with_detail)
    st["recheck_message"] = "auto-recheck ON - %d bag ID check honge" \
                            % len(todo_ids)
    save_state(st)
    ensure_supervisor()
    # ── pehla round TURANT start (user ko turant progress dikhe) ────────
    #    (supervisor hi round chalata hai - dobara start nahi karna!)
    round_res = _supervisor_tick(force=True, todo=todo_ids, active=True)
    r = (round_res or {}).get("bulk") or {}
    if not r:
        return {"ok": True, "started": False, "total": len(todo_ids),
                "sheet_total": len(ids),
                "skipped_shipped": len(skip_ids), "to_check": len(todo_ids),
                "recheck_active": True,
                "recheck_round": int((round_res or {}).get("round") or 0),
                "message": "Auto-recheck ON. %d bag ID ka data abhi nahi aaya "
                           "hai - check apne aap chalega (koi doosra bulk job "
                           "chal raha hai, isliye abhi queue me hai)."
                           % len(todo_ids)}
    if not r.get("ok"):
        return r
    st = state()
    st["started_at"] = _stamp()
    st["start_total"] = len(todo_ids)
    st["last_skip_shipped"] = len(skip_ids)
    st["last_to_check"] = len(todo_ids)
    st["last_started_at"] = _stamp()
    save_state(st)
    return {"ok": True, "started": True, "total": len(todo_ids),
            "sheet_total": len(ids),
            "skipped_shipped": len(skip_ids), "to_check": len(todo_ids),
            "already": bool(r.get("already")), "queued": bool(r.get("queued")),
            "recheck_active": True,
            "recheck_round": int((round_res or {}).get("round") or 0),
            "bags": r.get("bags"),
            "message": ("%d bag ID check honge - %d jinki shipments aa "
                        "chuki hain wo auto skip ho gaye. Jo IDs ka data "
                        "nahi aaya, wo apne aap dobara check honge jab tak "
                        "sab ka data na aa jaaye."
                        % (len(todo_ids), len(skip_ids)))}
