"""OUR AREAS - TELECALLER ke liye pincode areas + item keywords.

USER INSTRUCTION (10-Dec, round 13, verbatim):
  "TELECALLERS KE LIYE EK SECTION BANA DO OUR AREAS NAME SE JISME KI MAI
   PINCODES ADD KRUNGA KI KON KON SE AREAS PR TELECALLER KARNI HAI, ITEMS AND
   PINCODE MATCH HONE KE BAAD VO ORDERS AUTOMATIC TELECALLERS KO ASSIGN
   HONGY OR TELECALLER AGAR CONFIRMED KAR DEGA ORDER TOH VO ORDER DELIVERY
   BOY KO ASSIGN HO JAYEGA AUTOMATIC OR UNKE BRIDGE NUMBER BANA DIYE JAYENGY"

FLOW:
  1) Admin "OUR AREAS" section me area banata hai:
        name      : "Dwarka", "South Delhi" ...
        pincodes  : 110059, 110045, 110046 ...   (calling ke liye)
        keywords  : "Diabetic Patches" ...       (item match - optional)
  2) "Apply to current leads" dabate hi:
        - jo order ka pincode area me hai
          AUR (keywords diye hain to) item name me wo keywords hain
          -> us order ko TELECALLER assign hota hai (EQUAL distribution)
        - delivery boy: SIRF pincode map se + stock gate (12-Dec strict
          rule - round-robin fallback BAND)
  3) Telecaller lead par "Confirmed" karta hai
        -> core/advance.py on_status_changed -> order DELIVERY BOY ko
           assign + bridge numbers (existing flow).
  4) Telecaller ke bridge numbers bhi bante hain (side="tc").

Storage (PRIVATE - gitignored):
    private/our_areas.json
        {"order":   ["Dwarka", ...],
         "areas":   {"Dwarka": {"pincodes": [...], "keywords": [...],
                                "active": true, "at": "..."}}}
"""
import json
import os
import re
import threading
import time

try:
    from core import paths, leads, store
    from core import isttime
except ImportError:                     # direct module import
    from . import paths, leads, store    # type: ignore
    from . import isttime                # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "our_areas.json")

_lock = threading.RLock()


# ── file helpers ─────────────────────────────────────────────────────────
def _read(path=None, default=None):
    path = path or STATE_FILE
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return default if default is not None else {}


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _stamp():
    return isttime.stamp()


def _norm_pins(v):
    """Pincodes: comma / space / newline se split, 6-digit, unique."""
    if isinstance(v, str):
        v = re.split(r"[\s,;]+", v)
    out = []
    seen = set()
    for p in (v or []):
        p = re.sub(r"\D", "", str(p or ""))
        if len(p) != 6:
            continue
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def _norm_kw(v):
    """Item keywords: comma / newline se split, lowercase, unique."""
    if isinstance(v, str):
        v = re.split(r"[,;\n\r|]+", v)
    out = []
    seen = set()
    for k in (v or []):
        k = re.sub(r"\s+", " ", str(k or "").strip().lower())
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(k)
    return out


# ── state ────────────────────────────────────────────────────────────────
def load():
    d = _read()
    if not isinstance(d, dict):
        d = {}
    d.setdefault("order", [])
    d.setdefault("areas", {})
    if not isinstance(d["areas"], dict):
        d["areas"] = {}
    return d


def save(d):
    with _lock:
        d = d or {}
        d["updated"] = _stamp()
        if not _write(STATE_FILE, d):
            return None
    return d


def areas():
    """Ordered area list (admin order)."""
    d = load()
    raw = d.get("areas") or {}
    names = [str(x) for x in (d.get("order") or []) if str(x).strip()]
    for n in raw.keys():
        if str(n) not in names:
            names.append(str(n))
    out = []
    for i, n in enumerate(names):
        rec = raw.get(n) or {}
        pins = _norm_pins(rec.get("pincodes") or [])
        kws = _norm_kw(rec.get("keywords") or [])
        out.append({
            "name": n,
            "pincodes": pins,
            "pincode_count": len(pins),
            "keywords": kws,
            "keyword_count": len(kws),
            "active": rec.get("active", True) is not False,
            "at": rec.get("at") or "",
            "route": i + 1,
        })
    return out


def active_areas():
    return [a for a in areas() if a.get("active")]


def save_area(name, pincodes=None, keywords=None, active=None):
    """Area save (create + update)."""
    n = re.sub(r"\s+", " ", str(name or "").strip())
    if not n:
        return {"ok": False, "error": "area name is required"}
    if len(n) > 80:
        return {"ok": False, "error": "area name is too long"}
    with _lock:
        d = load()
        raw = d.get("areas") or {}
        rec = raw.get(n) or {"pincodes": [], "keywords": [], "active": True}
        if pincodes is not None:
            rec["pincodes"] = _norm_pins(pincodes)
        if keywords is not None:
            rec["keywords"] = _norm_kw(keywords)
        if active is not None:
            rec["active"] = bool(active)
        rec["at"] = _stamp()
        raw[n] = rec
        d["areas"] = raw
        order = [str(x) for x in (d.get("order") or []) if str(x).strip()]
        if n not in order:
            order.append(n)
        d["order"] = order
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not save the area (storage error)."}
    return {"ok": True, "area": [a for a in areas() if a["name"] == n][0]}


def delete_area(name):
    n = str(name or "").strip()
    with _lock:
        d = load()
        raw = d.get("areas") or {}
        existed = raw.pop(n, None) is not None
        d["areas"] = raw
        d["order"] = [x for x in (d.get("order") or []) if str(x) != n]
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not delete the area (storage error)."}
    return {"ok": True, "deleted": n, "existed": existed}


# ── matching ─────────────────────────────────────────────────────────────
def item_text(row, names_map=None):
    """Order ka item text (names joined) - lowercase.

    ⚠️ (10-Dec) shipments row_json me item_names nahi hota - items
       table se map aata hai (cached).
    """
    s = row.get("item_names") or row.get("item") or ""
    if not s and names_map is not None:
        s = names_map.get(str(row.get("shipment_id") or "")) or ""
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def area_match(row, area, names_map=None):
    """Order area me fit hota hai? (pincode + item keywords)"""
    if not area:
        return False
    if not area.get("active", True):
        return False
    pins = area.get("pincodes") or []
    if pins:
        pin = re.sub(r"\D", "", str(row.get("delivery_pincode") or ""))
        if pin not in pins:
            return False
    kws = area.get("keywords") or []
    if kws:
        txt = item_text(row, names_map)
        if not txt:
            return False
        for k in kws:
            if k not in txt:
                return False
    return True


_MATCH_CACHE = {"key": None, "at": 0.0, "rows": []}
MATCH_TTL = 60          # seconds - poora shipments scan har call par nahi


def matching_shipments(area_names=None, limit=5000, use_cache=True):
    """Area me fit hone wale orders (visible only).

    ⚠️ (10-Dec round-13) 60-second cache - poora shipments + items scan
       har request par bahut bhaari tha (68k shipments / 110k items).
    """
    wanted = None
    if area_names:
        wanted = {str(x).strip() for x in area_names if str(x or "").strip()}
    als = [a for a in areas()
           if a.get("active") and (wanted is None or a["name"] in wanted)]
    if not als:
        return []
    # ── cache key = area names + pincodes + keywords ─────────────────────
    key = repr(sorted((a["name"], tuple(a.get("pincodes") or []),
                        tuple(a.get("keywords") or [])) for a in als))
    if use_cache and _MATCH_CACHE["key"] == key \
            and (time.time() - _MATCH_CACHE["at"]) < MATCH_TTL:
        return list(_MATCH_CACHE["rows"])
    out = []
    try:
        rows = store.all_shipments()
    except Exception:
        rows = []
    try:
        names_map = store.shipment_item_names_map()
    except Exception:
        names_map = {}
    for s in rows:
        sid = s.get("shipment_id")
        if not sid:
            continue
        try:
            if store.is_excluded(sid):
                continue
        except Exception:
            pass
        for a in als:
            if area_match(s, a, names_map):
                out.append({
                    "shipment_id": sid,
                    "pincode": str(s.get("delivery_pincode") or ""),
                    "hub": s.get("delivery_hub") or "",
                    "item": names_map.get(sid) or s.get("item_names") or "",
                    "area": a["name"],
                })
                break
        if len(out) >= limit:
            break
    if use_cache:
        _MATCH_CACHE.update({"key": key, "at": time.time(),
                             "rows": list(out)})
    return out


def pincode_set():
    """Active areas ke saare pincodes."""
    out = set()
    for a in active_areas():
        out.update(a.get("pincodes") or [])
    return out


def keyword_set():
    """Active areas ke saare item keywords."""
    out = set()
    for a in active_areas():
        out.update(a.get("keywords") or [])
    return out


# ── telecaller roster (equal distribution) ───────────────────────────────
def telecallers():
    """Active telecallers (role tc / both)."""
    out = []
    for m in (leads.team() or []):
        role = str(m.get("role") or "").lower()
        if role not in ("tc", "both"):
            continue
        if m.get("active", True) is False:
            continue
        mob = str(m.get("mobile") or "").strip()
        if not mob:
            continue
        out.append({"mobile": mob, "name": m.get("name") or mob})
    return out


def _tc_loads(assignments=None):
    """Har telecaller ke paas kitne active leads hain (load balancing)."""
    a = assignments if assignments is not None else (leads.assignments() or {})
    loads = {}
    for rec in a.values():
        tc = str((rec or {}).get("tc") or "").strip()
        if tc:
            loads[tc] = loads.get(tc, 0) + 1
    return loads


def pick_tc(tcs, loads, rr):
    """Sabse kam load wala telecaller (tie -> round robin)."""
    if not tcs:
        return "", rr
    best = min(tcs, key=lambda t: (loads.get(t["mobile"], 0),
                                   tcs.index(t) % max(1, len(tcs))))
    # tie-break round-robin: same load wale me se next one
    mn = min(loads.get(t["mobile"], 0) for t in tcs)
    cands = [t for t in tcs if loads.get(t["mobile"], 0) == mn]
    pick = cands[rr % len(cands)]
    return pick["mobile"], rr + 1


# ── APPLY: orders -> telecallers (equal) ────────────────────────────────
def apply(area_names=None, by="our-areas", assign_dp=False, limit=5000,
          dry_run=False):
    """Area ke matching orders TELECALLERS ko assign karo (EQUAL load).

    - TC: sabse kam load wala active telecaller (tie -> round robin)
    - DP: DEFAULT OFF - delivery boy assignment TELECALLER ke "Confirmed"
      status par hota hai (advance.on_status_changed -> auto_assign_dp),
      jaisa user rule me hai. `assign_dp=True` se abhi bhi ho sakta hai.
    - Assignment ek hi file write me save hota hai (lost-update nahi).
    """
    tcs = telecallers()
    if not tcs:
        return {"ok": False,
                "error": "No active telecaller in the team - add one first"}
    rows = matching_shipments(area_names=area_names, limit=limit)
    if not rows:
        return {"ok": True, "assigned": 0, "matched": 0,
                "message": "No order matches these areas (pincode + item)"}
    dps = []
    try:
        mem = leads.team_stats()
        dps = mem.get("dps") or []
    except Exception:
        dps = []
    pinmap = {}
    try:
        pinmap = leads.pincode_map() or {}
    except Exception:
        pinmap = {}
    dp_mobiles = [str((d or {}).get("mobile") or "") for d in dps]
    dp_mobiles = [m for m in dp_mobiles if m]
    # ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF
    #    pincode map se + stock gate se. Round-robin fallback BAND.
    #    Stock gate ke liye rows (item ke saath) pehle se ready karo.
    _stock_ok = {}
    _gate_failed = False
    if assign_dp:
        try:
            from core import stockgate as _sg
            _gate_rows = [{"shipment_id": r.get("shipment_id"),
                           "item": r.get("item") or "",
                           "item_names": r.get("item") or ""}
                          for r in (rows or [])]
            _ok_rows, _blocked_rows = _sg.gate_rows(_gate_rows,
                                                    item_key="item")
            for _r in (_ok_rows or []):
                _stock_ok[str(_r.get("shipment_id") or "")] = True
            for _r in (_blocked_rows or []):
                _stock_ok[str(_r.get("shipment_id") or "")] = False
        except Exception:
            # gate lookup failure = fail closed (koi DP assign nahi)
            _stock_ok = {}
            _gate_failed = True
    with leads.assignment_lock():
        a = leads.assignments() or {}
        loads = _tc_loads(a)
        rr = 0
        now = _stamp()
        done = []
        per_tc = {}
        per_area = {}
        no_dp = 0
        stock_blocked = 0
        for row in rows:
            sid = row["shipment_id"]
            tc, rr = pick_tc(tcs, loads, rr)
            loads[tc] = loads.get(tc, 0) + 1
            rec = a.get(sid) or {"dp": "", "tc": ""}
            rec["tc"] = tc
            pin = row.get("pincode") or ""
            if assign_dp:
                dp = ""
                pm = (pinmap.get(pin) or {}) if pinmap else {}
                if pm:
                    cand = str(pm.get("mobile") or "").strip()
                    if cand and cand in dp_mobiles:
                        dp = cand
                # ⚠️ (12-Dec round-23) stock gate - product stock me hona
                #    chahiye (per-item keyword match).
                if dp and (_gate_failed or
                           _stock_ok.get(str(sid)) is False):
                    dp = ""
                    stock_blocked += 1
                if dp:
                    rec["dp"] = dp
                else:
                    # pincode map me DP nahi (ya stock nahi) -> KOI DP
                    # assign nahi (strict rule - round-robin fallback BAND).
                    no_dp += 1
                    if rec.get("dp"):
                        rec["dp"] = ""
            rec["at"] = now
            rec["by"] = by
            rec["area"] = row.get("area") or ""
            if pin:
                rec["pincode"] = pin
            a[sid] = rec
            done.append(sid)
            per_tc[tc] = per_tc.get(tc, 0) + 1
            per_area[row.get("area") or ""] = \
                per_area.get(row.get("area") or "", 0) + 1
        if not dry_run:
            leads.save_assignments(a)
            try:
                leads.log_assignment("assign", done, by=by,
                                     note="OUR AREAS -> telecallers")
            except Exception:
                pass
    return {
        "ok": True,
        "matched": len(rows),
        "assigned": len(done),
        "dry_run": bool(dry_run),
        "per_telecaller": per_tc,
        "per_area": per_area,
        # ⚠️ (12-Dec round-23) strict pincode + stock rule report
        "no_pincode_dp": no_dp,
        "stock_blocked": stock_blocked,
        "telecallers": [{"mobile": t["mobile"], "name": t["name"],
                          "assigned": per_tc.get(t["mobile"], 0)}
                         for t in tcs],
        "ids": done if dry_run else None,
    }


# ── summary (dashboard / section header) ─────────────────────────────────
def summary():
    als = areas()
    act = [a for a in als if a.get("active")]
    pins = pincode_set()
    kws = keyword_set()
    return {
        "areas": als,
        "count": len(als),
        "active_count": len(act),
        "pincode_count": len(pins),
        "pincodes": sorted(pins),
        "keywords": sorted(kws),
        "telecallers": telecallers(),
        "updated": (load() or {}).get("updated") or "",
    }
