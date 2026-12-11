"""BRIDGE NUMBERS - delivery boy ke liye bulk banaiye.

Pehle sirf ek shipment ka bridge banaya ja sakta tha (`/api/bridge/<sid>`)
aur wo bhi telecaller ke mobile se. Delivery boy ko apne area ke saare
shipments ke liye ek saath bridge number banane ka koi button nahi tha.

Yeh module:
  * target shipments dhoondta hai (assignment / pincodes / hub / all)
  * jinme bridge number pehle se hai unhe skip karta hai
  * background job chala ke TMS se bridge numbers laata hai (6 parallel)
  * har shipment ka bridge `data/bridge.json` me save karta hai
  * delivery boy ka apna bridge `private/bridge_sides.json` me save karta hai
"""
import os
import time

from core import advance, dpareas, ingest, leads, sq, store, tms
from core import isttime


def _norm_mobile(m):
    d = "".join(ch for ch in str(m or "") if ch.isdigit())
    if len(d) == 10 and d[0] in "6789":
        return d
    if len(d) == 12 and d.startswith("91"):
        return d[2:]
    return d


def dp_info(mobile, side="dp"):
    """Delivery boy / telecaller ki info (name, role, pincodes, bridge).

    `side` = "dp" (delivery boy) ya "tc" (telecaller) - dono ko bridge
    number chahiye (telecaller bhi customer ko call karta hai).
    """
    mob = _norm_mobile(mobile)
    if not mob:
        return {"ok": False, "error": "mobile number required"}
    side = "tc" if str(side or "dp").lower() == "tc" else "dp"
    mem = {m["mobile"]: m for m in leads.team()}
    m = mem.get(mob) or {}
    areas = dpareas.area_map()
    area = areas.get(mob) or {}
    if not m and not area:
        return {"ok": False,
                "error": "%s team me nahi hai (Team Members me add karo)" % mob}
    brec = advance.bridge_record(side, mob)
    return {"ok": True, "mobile": mob, "side": side,
            "name": m.get("name") or area.get("name") or mob,
            "role": m.get("role") or side,
            "active": m.get("active", True) is not False,
            "pincodes": area.get("pincodes") or [],
            "bridge": advance.bridge_for(side, mob),
            # ⚠️ dial-ready: "08069617777,132" (bridge + PIN ek saath)
            "bridge_display": brec.get("display") or "",
            "bridge_pin": brec.get("pin") or "",
            "bridge_expired": bool(brec.get("expired")),
            "bridge_date": brec.get("date") or "",
            "in_team": bool(m)}


def _assigned_ids(mob, side="dp"):
    """Us delivery boy / telecaller ke assigned shipments."""
    key = "tc" if str(side or "dp").lower() == "tc" else "dp"
    out = []
    for sid, rec in (leads.assignments() or {}).items():
        if str((rec or {}).get(key) or "") == mob:
            out.append(str(sid))
    return out


def _hub_ids(hub):
    """Hub ke shipments - SQL se (RAM me sab rows nahi)."""
    w, p = store._exclusion_sql("shipments")
    parts = ["delivery_hub = ?"]
    args = [str(hub or "")]
    if w:
        parts.append(w)
        args.extend(p)
    out = []
    for r in sq.iter_shipments(" AND ".join(parts), args):
        out.append(str(r.get("shipment_id") or ""))
    return [x for x in out if x]


def _pincode_ids(pins):
    """Pincode ke shipments - SQL se."""
    pins = [str(p).strip() for p in (pins or []) if str(p).strip()]
    if not pins:
        return []
    w, p = store._exclusion_sql("shipments")
    marks = ",".join("?" for _ in pins)
    parts = ["delivery_pincode IN (%s)" % marks]
    args = list(pins)
    if w:
        parts.append(w)
        args.extend(p)
    out = []
    for r in sq.iter_shipments(" AND ".join(parts), args):
        out.append(str(r.get("shipment_id") or ""))
    return [x for x in out if x]


def target_ids(mobile, scope="assigned", hub="", limit=300,
               skip_existing=True, include_delivered=False, side="dp"):
    """Target shipments + counts (preview ke liye)."""
    info = dp_info(mobile, side=side)
    if not info.get("ok"):
        return info
    mob = info["mobile"]
    side = info.get("side") or "dp"
    scope = (scope or "assigned").lower()
    if scope == "assigned":
        ids = _assigned_ids(mob, side=side)
    elif scope == "pincodes":
        ids = _pincode_ids(info.get("pincodes") or [])
    elif scope == "hub":
        ids = _hub_ids(hub)
    elif scope == "all":
        w, p = store._exclusion_sql("shipments")
        ids = [str(x) for x in sq.shipment_ids(w, p)]
    else:
        return {"ok": False, "error": "unknown scope %s" % scope}
    # excluded (hidden) shipments skip
    try:
        ids = [i for i in ids if not store.is_excluded(i)]
    except Exception:
        pass
    already = 0
    delivered = 0
    try:
        have = ingest.read_bridge(store.DATA_DIR) or {}
    except Exception:
        have = {}
    # Delivered / Delivery_Update ke liye bridge number nahi banata
    delivered_ids = set()
    if not include_delivered and ids:
        try:
            marks = ",".join("?" for _ in ids[:3000])
            for _r in sq.iter_shipments(
                    "shipment_id IN (%s)" % marks, ids[:3000]):
                _st = str(_r.get("status") or "").strip().lower()
                if _st in ("delivered", "delivery_update"):
                    delivered_ids.add(str(_r.get("shipment_id") or ""))
        except Exception:
            delivered_ids = set()
    keep = []
    expired_cnt = 0
    # ⚠️ (08-Dec) Bridge DAY-SCOPED hai (IST midnight ke baad expire).
    #    Shipment-level `bridge.json` me ab `date` bhi hota hai - purane
    #    din ka bridge "already have" count karke naye bridge fetch ko
    #    SKIP kar deta tha (delivery boy ko expired number milta).
    #    Is liye: sirf AAJ ka bridge skip hoga.
    try:
        from core import advance as _adv8d
        _today_ist = _adv8d._today()
    except Exception:
        # ⚠️ (09-Dec) IST - bridge.json ka "date" IST me hota hai,
        #    fallback bhi IST hona chahiye (UTC hota to purana bridge
        #    "aaj ka" samajh jata tha).
        _today_ist = isttime.today()
    for sid in ids:
        if sid in delivered_ids:
            delivered += 1
            continue
        _rec = have.get(sid) or {}
        if skip_existing and _rec.get("bridge"):
            _d = str(_rec.get("date") or "")
            if _d != _today_ist:
                # Purana bridge (ya purana format - date nahi hai) ->
                # dobara fetch karna hai. Bina date ke record ka trust
                # nahi kar sakte (day-scoped rule).
                expired_cnt += 1
            else:
                already += 1
                continue
        keep.append(sid)
    keep.sort()
    capped = keep[:max(1, int(limit or 300))]
    return {"ok": True, "mobile": mob, "name": info.get("name"),
            "side": side,
            "scope": scope, "hub": hub,
            "pincodes": info.get("pincodes") or [],
            "matched": len(ids), "already_have_bridge": already,
            "expired_bridge": expired_cnt,
            "delivered_skipped": delivered,
            "need_bridge": len(keep), "taking": len(capped),
            "ids": capped,
            "existing_bridge": info.get("bridge") or "",
            # ⚠️ dial-ready: "08069617777,132" (bridge + PIN ek saath)
            "existing_bridge_display": info.get("bridge_display") or "",
            "existing_bridge_pin": info.get("bridge_pin") or "",
            "existing_bridge_expired": bool(info.get("bridge_expired")),
            "existing_bridge_date": info.get("bridge_date") or ""}


def run_bridge_bulk(mobile, scope="assigned", hub="", limit=300,
                    progress=None, include_delivered=False, side="dp"):
    """Bridge numbers banao (blocking - background job me chalta hai).

    `side` = "dp" (delivery boy) ya "tc" (telecaller) - dono ke liye
    bridge + PIN banaya jaata hai.
    """
    t = target_ids(mobile, scope=scope, hub=hub, limit=limit,
                   include_delivered=include_delivered, side=side)
    if not t.get("ok"):
        return t
    ids = t["ids"]
    if not ids:
        return {"ok": True, "made": 0, "message": "No shipment needs a bridge "
                "number", "target": t}
    stats = {}

    def _prog(done, total, msg):
        if progress:
            progress(done, total, msg)

    res = tms.bridge_many(ids, phone=t["mobile"], timeout=180,
                          progress=_prog, stats=stats,
                          owner="bridge-bulk-%s" % (t.get("side") or "dp"))
    good = {}
    for sid, rec in (res or {}).items():
        if (rec or {}).get("bridge"):
            good[sid] = rec
    # ⚠️ (09-Dec) BUG FIX: pehle persist failure chup-chaap ignore hota
    #    tha - admin ko "300 bridge numbers created" dikhta tha par
    #    private/bridge.json write hi nahi hua tha (disk full / lock).
    #    Delivery boy ko phir bhi number nahi milta aur poori relay
    #    bandwidth dubara waste hoti. Ab error loud hota hai.
    _persist_err = ""
    if good:
        try:
            ingest.merge_bridge(good, store.DATA_DIR)
        except Exception as e:
            _persist_err = "%s: %s" % (type(e).__name__, e)
    # delivery boy / telecaller ka APNA bridge number save karo
    _side = t.get("side") or "dp"
    if good and not _persist_err:
        try:
            advance.set_bridges(_side, t["mobile"], good)
        except Exception as e:
            _persist_err = "%s: %s" % (type(e).__name__, e)
    brec = advance.bridge_record(_side, t["mobile"])
    return {"ok": not _persist_err, "made": len(good),
            "failed": len(ids) - len(good),
            "total": len(ids), "side": _side,
            **({"error": "Could not save the bridge numbers: %s"
                % _persist_err} if _persist_err else {}),
            "target": {k: v for k, v in t.items()
                       if k != "ids"},
            "bridge": (advance.bridge_for(_side, t["mobile"]) or ""),
            # ⚠️ dial-ready: "08069617777,132"
            "bridge_display": brec.get("display") or "",
            "bridge_pin": brec.get("pin") or "",
            "bridge_expired": bool(brec.get("expired")),
            "bridge_date": brec.get("date") or "",
            "sample": [{"shipment_id": k, "bridge": v.get("bridge"),
                        "pin": v.get("pin") or "",
                        "date": v.get("date") or ""}
                       for k, v in list(good.items())[:10]]}
