"""DP CAPACITY LIMIT - ek delivery boy par kitne parcel (per day).

Jab kisi DP ke paas 50 parcel ho gaye to naya parcel agle DP ko diya
jaata hai (route order me). Isse ek hi DP par sab kuch nahi pile up hota.

Config: `private/dp_capacity.json`  {"limits": {"<mobile>": 50},
                                      "default": 0}

`default` 0 matlab koi limit nahi. Har DP ka apna limit bhi ho sakta hai.

Count: aaj ki date ko us DP ke paas jo parcels ASSIGN hue hain (lead_status
me 'at' date aaj ki ho) - ya phir seedha assignments count.
"""
import json
import os
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "dp_capacity.json")

# ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment sirf
#    PINCODE se hoti hai - capacity cross hone par doosre DP ko shift
#    BAND (warna pincode rule toot'ta tha). Load report phir bhi milta
#    rahega (dashboard ke liye).
SHIFT_ENABLED = False

_lock = threading.Lock()


def _stamp():
    # ⚠️ (09-Dec) IST - assignment "at" ke saath match hona chahiye.
    return isttime.stamp()


def _read():
    try:
        with open(FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FILE)
        return True
    except Exception:
        return False


def limits():
    d = _read()
    lim = d.get("limits") or {}
    return {"limits": lim if isinstance(lim, dict) else {},
            "default": int(d.get("default") or 0)}


def set_limit(mobile, n, default=None):
    with _lock:
        d = _read()
        lim = d.get("limits") or {}
        m = str(mobile or "").strip()
        if not m:
            return {"ok": False, "error": "mobile is required"}
        try:
            v = int(n)
        except Exception:
            return {"ok": False, "error": "limit must be a number"}
        if v <= 0:
            lim.pop(m, None)
        else:
            lim[m] = v
        d["limits"] = lim
        if default is not None:
            try:
                d["default"] = int(default)
            except Exception:
                pass
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) BUG FIX: pehle `_write` ka result ignore hota tha
        #    -> DP ka capacity limit save nahi hua par admin ko "saved"
        #    dikha. Limit ke bina DP par limit se zyada parcel chala
        #    jata hai (yahi capacity limit rokne ke liye hai).
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the capacity limit "
                             "(storage error)."}
    return {"ok": True, "limits": limits()}


def set_default(n):
    try:
        d = _read()
        d["default"] = int(n)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) same fix - default limit save nahi hua to
        #    har DP par limit lagana hi nahi hoga.
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the default limit "
                             "(storage error)."}
    except Exception:
        pass
    return {"ok": True, "limits": limits()}


def limit_for(mobile):
    cfg = limits()
    v = cfg["limits"].get(str(mobile or "").strip())
    if v is None:
        v = cfg.get("default") or 0
    return int(v or 0)


def load_today(mobile=None, day=None):
    """Aaj kitne ACTIVE parcel us DP ke paas hain.

    Terminal app statuses (delivered / cancelled / RTO) aur shipment
    exclusion rules capacity consume nahi karte.  Warna ek pura din ka
    delivered load, reopened LEAD ko doosre DP par shift kar deta tha.
    """
    day = day or isttime.today()
    try:
        from core import leads, ops, store
        a = leads.assignments()
        sm = ops.status_map()
    except Exception:
        return {}
    out = {}
    for sid, rec in a.items():
        dp = rec.get("dp") or ""
        if not dp:
            continue
        st = (sm.get(sid) or {})
        if str(st.get("status") or "") in ops.TERMINAL_STATUSES:
            continue
        try:
            if store.is_shipment_excluded(sid):
                continue
        except Exception:
            # Unknown exclusion result: do not consume capacity.
            continue
        at = str(st.get("at") or rec.get("at") or "")
        if day and at and not at.startswith(day):
            continue
        out[dp] = out.get(dp, 0) + 1
    if mobile:
        return {str(mobile): out.get(str(mobile), 0)}
    return out


def _next_dp(preferred, order, load=None):
    """Route order me preferred ke baad wala DP (jiska limit full na ho)."""
    if not order:
        return ""
    try:
        i = order.index(preferred)
    except ValueError:
        i = -1
    load = load or {}
    for step in range(1, len(order) + 1):
        cand = order[(i + step) % len(order)]
        if cand == preferred:
            continue
        lim = limit_for(cand)
        if lim <= 0 or load.get(cand, 0) < lim:
            return cand
    return ""


def enforce(rows, by="capacity"):
    """Limit cross kar gayi DP ko agle DP pe shift karo.

    rows: [{shipment_id, dp, pincode}]  ->  list mutate hoti hai

    ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF
    pincode se hoti hai - capacity cross hone par parcel DOOSRE DP ko
    shift NAHI hoga (pincode rule toot'ta tha). Shift band hai:
    overloaded DP ke parcels usi DP ke queue me rahenge. Load report
    phir bhi milta rahega (dashboard ke liye).
    """
    try:
        from core import advance, leads
        # Only active team members / active areas may receive a NEW parcel.
        # The raw route order also contains inactive UI entries, so it must
        # not be used as the capacity fallback roster.
        order = advance.active_dp_order()
    except Exception:
        # Roster lookup failure is fail-closed: moving a parcel to an
        # unverified DP is worse than leaving it in place.
        order = []
    load = load_today()
    moved = 0
    details = {}
    # ⚠️ (12-Dec round-23) SHIFT BAND - strict pincode rule.
    if not SHIFT_ENABLED:
        return {"moved": 0, "from": details, "load": load,
                "shift_disabled": True}
    # ⚠️ (09-Dec) shared assignment lock (lost-update fix) - poora
    #    read-modify-write ek transaction jaisa.
    with leads.assignment_lock():
        a = leads.assignments()
        for r in rows:
            dp = str(r.get("dp") or "").strip()
            if not dp:
                continue
            lim = limit_for(dp)
            if lim <= 0:
                continue
            if load.get(dp, 0) < lim:
                continue
            nd = _next_dp(dp, order, load)
            if not nd or nd == dp:
                continue
            r["dp"] = nd
            load[nd] = load.get(nd, 0) + 1
            sid = r.get("shipment_id")
            if sid:
                rec = a.get(sid) or {}
                rec["dp"] = nd
                rec["at"] = _stamp()
                rec["by"] = by
                a[sid] = rec
            moved += 1
            details[dp] = details.get(dp, 0) + 1
        if moved:
            leads.save_assignments(a)
    return {"moved": moved, "from": details, "load": load}


def report():
    cfg = limits()
    load = load_today()
    order = []
    try:
        from core import advance
        order = advance.dp_route_order()
    except Exception:
        pass
    rows_out = []
    for dp in order:
        lim = int(cfg["limits"].get(dp) or cfg.get("default") or 0)
        n = load.get(dp, 0)
        rows_out.append({"dp": dp, "assigned_today": n, "limit": lim,
                         "full": bool(lim and n >= lim)})
    return {"ok": True, "rows": rows_out, "default": cfg.get("default") or 0,
            "limits": cfg["limits"]}
