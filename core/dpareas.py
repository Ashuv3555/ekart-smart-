"""DELIVERY BOY AREAS & ROUTES - pincode-wise working data ka source.

Ek delivery boy ka **area** = uske route ke pincodes. Admin in areas ko
drag & drop se order karta hai - wahi order decide karta hai ki kaun sa
route PEHLE niklega (pehle ki calling, doosri ki calling, teesri ki...).

Rules:
  * **Serve pincodes = SAARE active areas ke pincodes ka union.**
    Alag "serve pincode" list ki zaroorat nahi - jo pincode delivery boy
    ko assign hai, wahi hum serve karte hain.
  * Pincode-wise filter isi list se aata hai.
  * Assignment bhi isi map se hoti hai (pincode -> delivery boy).
  * Area order = route order = calling order.

Storage (PRIVATE - gitignored, public repo safe):
    private/dp_areas.json
        {"order":   [<delivery boy mobiles>],
         "areas":   {"<mobile>": {"name": "North",
                                  "pincodes": ["110001", ...],
                                  "active": true}}}

Team ke saath merge: jis delivery boy ka area nahi hai, wo bhi list me
aata hai (empty pincodes) taki admin usko area de sake.
"""
import json
import os
import re
import threading
import time

try:
    from core import leads, paths
    from core import isttime
except ImportError:                     # direct module import
    from . import leads, paths          # type: ignore
    from . import isttime                # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "dp_areas.json")

_lock = threading.RLock()


# ── file helpers ─────────────────────────────────────────────────────────
def _read(path=None, default=None):
    # path default me nahi - module ka STATE_FILE runtime par change ho
    # sakta hai (test me temp folder), isliye yahan se padho.
    path = path or STATE_FILE
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _write(path, data):
    """State file likho. True = saved, False = storage error.

    ⚠️ (09-Dec) pehle success par `None` return karta tha (silent) -
       ab har caller `if not _write(...)` se pakad sakta hai.
    """
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _stamp():
    # ⚠️ (09-Dec) IST
    return isttime.stamp()


def _norm_mobile(m):
    d = re.sub(r"\D", "", str(m or ""))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    return d


def _norm_pincodes(v):
    """Pincodes list - comma / space / newline se split, clean, unique."""
    if isinstance(v, str):
        v = re.split(r"[\s,;]+", v)
    out = []
    seen = set()
    for p in (v or []):
        p = str(p or "").strip()
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


# ── raw state ────────────────────────────────────────────────────────────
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
    """State save karo. False = save NAHI hua (storage error)."""
    with _lock:
        d = d or {}
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) BUG FIX: pehle `_write` ka result ignore hota tha
        #    -> DP ka area/pincode edit save nahi hua par admin ko "saved"
        #    dikha. Uske baad auto-assign OLD pincode map use karta ->
        #    parcel GALAT DP ko chala jata hai. Ab fail loudly.
        if not _write(STATE_FILE, d):
            return None
    return d


# ── team merge ───────────────────────────────────────────────────────────
def _team_dps():
    try:
        return [m for m in leads.team() if m.get("role") in ("dp", "both")]
    except Exception:
        return []


def dp_order():
    """Delivery boy mobiles - route order me."""
    d = load()
    order = [str(x) for x in (d.get("order") or []) if str(x).strip()]
    known = set(order)
    for m in _team_dps():
        mob = _norm_mobile(m.get("mobile"))
        if mob and mob not in known:
            order.append(mob)
            known.add(mob)
    for mob in (d.get("areas") or {}).keys():
        if mob not in known:
            order.append(mob)
            known.add(mob)
    return order


def areas():
    """Ordered area list (route order) + team merge."""
    d = load()
    raw = d.get("areas") or {}
    team = {}
    for m in _team_dps():
        team[_norm_mobile(m.get("mobile"))] = m
    out = []
    for i, mob in enumerate(dp_order()):
        rec = raw.get(mob) or {}
        tm = team.get(mob) or {}
        pins = _norm_pincodes(rec.get("pincodes") or [])
        out.append({
            "mobile": mob,
            "name": (rec.get("name") or tm.get("name") or mob).strip(),
            "pincodes": pins,
            "pincode_count": len(pins),
            "active": rec.get("active", True) is not False,
            "route": i + 1,
            "in_team": bool(tm),
        })
    return out


def area_map():
    """{mobile: area} - sirf saved areas."""
    d = load()
    raw = d.get("areas") or {}
    out = {}
    for mob, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        out[str(mob)] = {
            "mobile": str(mob),
            "name": (rec.get("name") or "").strip(),
            "pincodes": _norm_pincodes(rec.get("pincodes") or []),
            "active": rec.get("active", True) is not False,
        }
    return out


# ── mutations ────────────────────────────────────────────────────────────
def save_area(mobile, name=None, pincodes=None, active=None):
    """Ek delivery boy ka area save (name + pincodes + active)."""
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "a mobile number is required"}
    with _lock:
        d = load()
        raw = d.get("areas") or {}
        rec = raw.get(mob) or {"name": "", "pincodes": [], "active": True}
        if name is not None:
            rec["name"] = str(name).strip()
        if pincodes is not None:
            rec["pincodes"] = _norm_pincodes(pincodes)
        if active is not None:
            rec["active"] = bool(active)
        rec["at"] = _stamp()
        raw[mob] = rec
        d["areas"] = raw
        order = [str(x) for x in (d.get("order") or []) if str(x).strip()]
        if mob not in order:
            order.append(mob)
        d["order"] = order
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not save the DP area (storage error)."}
    return {"ok": True, "area": area_map().get(mob)}


def delete_area(mobile):
    """Area hatao (delivery boy team me se nahi hata)."""
    mob = _norm_mobile(mobile)
    with _lock:
        d = load()
        raw = d.get("areas") or {}
        raw.pop(mob, None)
        d["areas"] = raw
        d["order"] = [x for x in (d.get("order") or []) if str(x) != mob]
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not delete the DP area (storage error)."}
    return {"ok": True, "deleted": mob}


def set_order(mobiles):
    """Drag & drop order save (route / calling order)."""
    order = []
    seen = set()
    for m in (mobiles or []):
        mob = _norm_mobile(m)
        if mob and mob not in seen:
            seen.add(mob)
            order.append(mob)
    with _lock:
        d = load()
        cur = [str(x) for x in (d.get("order") or []) if str(x).strip()]
        # jo list me nahi hai unko end me rakho
        for m in cur + [x["mobile"] for x in areas()]:
            if m not in seen:
                seen.add(m)
                order.append(m)
        d["order"] = order
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not save the route order (storage error)."}
    return {"ok": True, "order": order}


# ── DELIVERY BOY (team + area ek saath) ──────────────────────────────────
def add_dp(name, mobile, pincodes=None, active=True):
    """Naya delivery boy add karo (team list + uska area).

    Team me add hote hi wo app ke 'Delivery Boy' signup list me aa jaata
    hai aur area me uske route ke pincodes assign ho jaate hain.
    """
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "a mobile number is required"}
    mem = leads.add_member(name or mob, mob, role="dp", active=active)
    area = save_area(mob, name=name or mob, pincodes=pincodes or [],
                     active=active)
    return {"ok": True, "member": mem.get("member") or {},
            "area": area.get("area") or {}}


def remove_dp(mobile, reassign_to=None):
    """Delivery boy hatao - team se, area se aur uske leads se.

    Uske leads kisi aur delivery boy ko de diye jaate hain (taaki koi
    parcel orphan na ho). Koi delivery boy nahi bacha to sirf DP hat
    jaata hai (lead TC ke paas hi rehta hai).

    ⚠️ (12-Dec round-23) STRICT RULE: jab admin target EXPLICITLY nahi
    diya, to parcel ARBITRARY ("others[0]") DP par nahi jaata - naye
    pincode map me jis DP ke area me wo pincode hai wahi milta hai;
    warna parcel unassigned reh jata hai (calls flow chalti rahegi).
    """
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "a mobile number is required"}
    # ⚠️ (09-Dec) reassign target PEHLE check karo (kuch bhi mutate
    #    karne se pehle) - admin ne jo DP maanga hai wo agar list me
    #    nahi hai to uske parcels SILENTLY kisi AUR DP (others[0]) ko
    #    chala jate the. Ab error - kuch bhi badla nahi jata.
    asked = _norm_mobile(reassign_to) if reassign_to else ""
    if asked and asked not in [m for m in dp_order()]:
        return {"ok": False,
                "error": "Unknown delivery boy: %s (parcel reassign nahi "
                         "kiya)" % asked}
    with _lock:
        d = load()
        raw = d.get("areas") or {}
        raw.pop(mob, None)
        d["areas"] = raw
        d["order"] = [x for x in (d.get("order") or []) if str(x) != mob]
        # ⚠️ (09-Dec) save ka result check karo - pehle ignore hota tha
        #    (storage error par admin ko "removed" dikhta tha par area
        #    wahi rehta -> DP ko parcels milte rahi).
        if save(d) is None:
            return {"ok": False,
                    "error": "Could not remove the DP area (storage error)."}
        # team se hatao
        mem = [m for m in leads.team() if m.get("mobile") != mob]
        leads.save_team(mem)
        # ⚠️ list ABHI banao (team se hatne ke BAAD) - warna target me
        #    wahi DP aa jata jo humne hata diya hai aur uske parcels
        #    usi (deleted) DP ko reassign ho jate.
        others = [m for m in dp_order()]
        target = asked if asked in others else (others[0] if others else "")
        # ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF
        #    pincode se hoti hai. Jab admin ne target EXPLICITLY nahi
        #    diya, to hataaye DP ke parcels ko ARBITRARY ("others[0]")
        #    DP par daalna galat hai - wo pincode rule toot'ta tha.
        #    Ab har parcel ko NAYA pincode map dekh kar assign hota hai
        #    (jiska area me wo pincode hai); jiska koi DP nahi -> parcel
        #    unassigned (telecaller/calls flow chalti rahegi).
        if not asked:
            target = ""
        # ⚠️ (09-Dec) shared assignment lock (lost-update fix)
        with leads.assignment_lock():
            a = leads.assignments()
            moved = 0
            unassigned = 0
            new_map = {}
            if not target:
                try:
                    new_map = pincode_map() or {}
                except Exception:
                    new_map = {}
            for sid, rec in list(a.items()):
                if rec.get("dp") != mob:
                    continue
                if target:
                    rec["dp"] = target
                else:
                    pin = str(rec.get("pincode") or "").strip()
                    if not pin:
                        try:
                            from core import advance as _adv
                            pin = str(_adv._pin_for(sid) or "").strip()
                        except Exception:
                            pin = ""
                    new_dp = str(new_map.get(pin) or "").strip()
                    if new_dp:
                        rec["dp"] = new_dp
                    else:
                        rec.pop("dp", None)
                        unassigned += 1
                rec["at"] = _stamp()
                rec["by"] = "routes"
                moved += 1
            if moved:
                leads.save_assignments(a)
    return {"ok": True, "deleted": mob, "reassigned": moved,
            "new_dp": target,
            "unassigned": unassigned if not asked else 0}


# ── derived data ─────────────────────────────────────────────────────────
def pincode_map():
    """pincode -> delivery boy mobile (active areas, route order wins)."""
    out = {}
    for a in areas():
        if not a.get("active"):
            continue
        for pin in a.get("pincodes") or []:
            # pehle wala area (route order) priority rakhta hai
            out.setdefault(pin, a["mobile"])
    return out


def serve_pincodes():
    """Serve pincodes = SAARE active areas ke pincodes (sorted)."""
    return sorted(pincode_map().keys())


def summary():
    a = areas()
    pins = serve_pincodes()
    return {
        "areas": a,
        "count": len(a),
        "active_count": len([x for x in a if x.get("active")]),
        "serve_pincodes": pins,
        "serve_count": len(pins),
        "order": dp_order(),
    }
