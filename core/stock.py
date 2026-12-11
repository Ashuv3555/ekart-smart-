"""MANUAL STOCK MASTER  (round-14, 10-Dec-2026)

USER RULE: "stock jahan-jahan link ho raha hai sab jagah sahi se karna hai"

Ye module user ka APNA stock table manage karta hai (sheet snapshot se alag):

    private/manual_stock.json
    {
      "updated": "2026-12-10 17:00:00",
      "rows": [
        {"id": "STK0001",
         "item_name": "Diabetic Patches Lower Blood Glucose",
         "keyword": "diabetic patches",       # legacy / primary keyword
         "keywords": ["diabetic patches",      # multiple matching keywords
                      "blood glucose patches"],
         "quantity": 1000,       # kitna stock hai (available pieces)
         "price": 249.0,         # per piece price
         "note": "",
         "active": true,
         "at": "2026-12-10 17:00:00"}
      ]
    }

KEYWORDS = POORE WORD / PHRASES (core/phrasematch.py):
  "diabetic"           -> "Diabetic Patches ..." MATCH, "Prediabetic" NO
  "detox foot patches" -> "Detox Foot Patches (Pack of 2)" MATCH

Ek product ke multiple keywords ho sakte hain. Order tab match hota hai
jab usme koi bhi keyword poora aaye. Admin keyword list ko baad me edit
karke add/remove kar sakta hai. Purana single `keyword` field bhi supported
rehta hai; `keywords` list uska backward-compatible extension hai.

DEMAND (live orders):
  Har keyword ke against live order counts nikalte hain -
  total / pending / dispatched / delivered / cancelled.
  Multiple keywords me ek hi order ek hi baar count hota hai.
  `remaining = quantity - (orders jo abhi stock consume karenge)`.

STOCK GATE LINK:
  core/stockgate.py yahan se manual stock padhta hai - user ka apna stock
  sheet snapshot se ZYADA authoritative hai (manual = latest live entry).
"""
import json
import os
import re
import threading
import time

from core import isttime, paths, phrasematch

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "manual_stock.json")

_lock = threading.RLock()
_mem = {"rows": None, "at": 0.0}

# stock consume karne wale order statuses (in transit / delivered)
_ASSIGNED_STATES = ("expected", "in_transit", "manifest", "shipped",
                    "dispatched", "out_for_delivery", "delivered",
                    "undelivered", "delivery_attempted")


def _stamp():
    """IST timestamp (server UTC hai - isttime hi sahi source hai)."""
    return isttime.stamp()


def _replace(tmp, path):
    import platform
    for _ in range(6):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(0.25)
        except Exception:
            return False
    return False


def _write(d):
    try:
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        tmp = FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        if _replace(tmp, FILE):
            return True
        try:
            os.remove(tmp)
        except Exception:
            pass
    except Exception:
        return False
    return False


def _blank():
    return {"updated": "", "rows": []}


def load():
    """Raw file data."""
    with _lock:
        if _mem["rows"] is not None and (time.time() - _mem["at"]) < 30:
            return _mem["rows"]
        d = _blank()
        try:
            if os.path.exists(FILE):
                with open(FILE, encoding="utf-8") as f:
                    raw = json.load(f) or {}
                rows = raw.get("rows")
                if not isinstance(rows, list):
                    rows = []
                d = {"updated": raw.get("updated") or "", "rows": rows}
        except Exception:
            d = _blank()
        _mem["rows"] = d
        _mem["at"] = time.time()
        return d


def save(d):
    """Persist (atomic)."""
    with _lock:
        d = dict(d or {})
        d["updated"] = _stamp()
        if _write(d):
            _mem["rows"] = d
            _mem["at"] = time.time()
            return True
        return False


def _new_id():
    return "STK%04d" % (int(time.time() * 1000) % 100000)


def _clean_keyword(value):
    """Keyword text - spaces clean, original spelling preserved."""
    return re.sub(r"\s+", " ", str(value or "").strip())


def _keyword_key(value):
    """Case/punctuation-insensitive comparison key."""
    return phrasematch.normalize(value)


def _split_keyword_values(value):
    """One text cell se multiple keyword values (comma / pipe / newline)."""
    if value is None:
        return []
    raw = list(value) if isinstance(value, (list, tuple, set)) else [value]
    out = []
    for item in raw:
        if isinstance(item, (list, tuple, set)):
            out.extend(_split_keyword_values(item))
            continue
        for part in re.split(r"[,;|\n\t]+", str(item)):
            text = _clean_keyword(part)
            if text:
                out.append(text)
    return out


def normalize_keywords(*values):
    """Public keyword normalizer - order preserve, duplicate remove."""
    out = []
    seen = set()
    for value in values:
        for kw in _split_keyword_values(value):
            key = _keyword_key(kw)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(kw)
    return out


def _keywords_from_row(row):
    """Stored row se keyword list (legacy `keyword` supported)."""
    row = row or {}
    listed = row.get("keywords")
    if isinstance(listed, (list, tuple)):
        kws = normalize_keywords(listed)
        if kws:
            return kws
    return normalize_keywords(row.get("keyword"))


def _enrich_row(row):
    """Public row me normalized `keywords` + legacy primary `keyword`."""
    out = dict(row or {})
    kws = _keywords_from_row(out)
    out["keywords"] = kws
    if kws:
        out["keyword"] = kws[0]
    return out


def rows(active_only=False):
    """Stock rows (list); legacy rows bhi `keywords` list ke saath."""
    out = []
    for r in (load().get("rows") or []):
        if not isinstance(r, dict):
            continue
        if active_only and r.get("active") is False:
            continue
        out.append(_enrich_row(r))
    return out


def _clean_num(v, default=0):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


def save_row(data):
    """Create / update ek stock row.

    data = {"id": optional, "item_name": str,
            "keywords": [str, ...],       # multiple matching keywords
            "keyword": str,               # legacy / primary keyword
            "quantity": num, "price": num, "note": str, "active": bool}

    DEDUCTION MODEL (round-14):
      `quantity` = user ka TOTAL stock (jab usne enter kiya).
      Row banne ke waqt live order counts ka snapshot (base_*) store hota
      hai - sirf uske BAAD ke dispatch/delivered orders stock deduct
      karte hain. Isse purane (purane din ke) deliveries naye stock ko
      ghaata nahi.
      User stock badhna chahta hai to quantity badha do (delta add hoga).

      Keyword set change (add/remove/edit) par naya baseline banta hai.
      Isse naye keyword ke purane deliveries nayi stock ghaate nahi, jabki
      abhi pending order ki demand stock se turant compare hoti hai.
    """
    data = data or {}
    with _lock:
        d = load()
        rs = list(d.get("rows") or [])
        rid = str(data.get("id") or "").strip()
        now = _stamp()
        rec = None
        if rid:
            for i, x in enumerate(rs):
                if str(x.get("id") or "") == rid:
                    rec = x
                    rs.pop(i)
                    break

        item_name = str(data.get("item_name") if "item_name" in data
                        else ((rec or {}).get("item_name") or "")).strip()
        old_kws = _keywords_from_row(rec or {})
        has_kw_input = ("keywords" in data or "keyword" in data)
        if has_kw_input:
            # `keyword` primary/legacy field hai; list uske baad aati hai.
            new_kws = normalize_keywords(data.get("keyword"),
                                         data.get("keywords"))
        else:
            new_kws = list(old_kws)
        if not new_kws and item_name:
            new_kws = [item_name]
        if not item_name and not new_kws:
            return {"ok": False, "error": "Item name ya keyword daalo"}

        qty = _clean_num(data.get("quantity") if "quantity" in data
                         else ((rec or {}).get("quantity")), 0)
        price = _clean_num(data.get("price") if "price" in data
                           else ((rec or {}).get("price")), 0)
        note = str(data.get("note") if "note" in data
                   else ((rec or {}).get("note") or "")).strip()
        active = bool(data.get("active") if "active" in data
                      else ((rec or {}).get("active", True)))

        if rec is None:
            rec = {"id": _new_id(), "at": now}
            # naya row -> baseline snapshot (purane deliveries deduct na karein)
            rec.update(_baseline(new_kws))
        else:
            old_set = set(_keyword_key(k) for k in old_kws)
            new_set = set(_keyword_key(k) for k in new_kws)
            if old_set != new_set:
                # keyword set badla -> naya baseline
                rec.update(_baseline(new_kws))

        rec.update({
            "item_name": item_name,
            "keyword": new_kws[0] if new_kws else "",
            "keywords": list(new_kws),
            "quantity": qty,
            "price": price,
            "note": note,
            "active": active,
            "updated_at": now,
        })
        rs.append(rec)
        save({"rows": rs})
        return {"ok": True, "row": _enrich_row(rec)}


def add_keyword(rid, keyword):
    """Existing stock row me keyword add (admin future edit support)."""
    rid = str(rid or "").strip()
    additions = normalize_keywords(keyword)
    if not rid or not additions:
        return {"ok": False, "error": "stock row id aur keyword chahiye"}
    with _lock:
        d = load()
        rs = list(d.get("rows") or [])
        target = None
        for i, x in enumerate(rs):
            if str(x.get("id") or "") == rid:
                target = x
                rs.pop(i)
                break
        if target is None:
            return {"ok": False, "error": "stock row nahi mila"}
        current = _keywords_from_row(target)
        seen = set(_keyword_key(k) for k in current)
        added = []
        for kw in additions:
            key = _keyword_key(kw)
            if key in seen:
                continue
            seen.add(key)
            current.append(kw)
            added.append(kw)
        if not added:
            return {"ok": True, "row": _enrich_row(target),
                    "added": [], "already_present": True}
        target["keywords"] = current
        target["keyword"] = current[0]
        target.update(_baseline(current))
        target["updated_at"] = _stamp()
        rs.append(target)
        save({"rows": rs})
        return {"ok": True, "row": _enrich_row(target), "added": added}


def remove_keyword(rid, keyword):
    """Existing stock row se ek keyword remove (last keyword nahi hata sakta)."""
    rid = str(rid or "").strip()
    wanted = normalize_keywords(keyword)
    if not rid or not wanted:
        return {"ok": False, "error": "stock row id aur keyword chahiye"}
    target_key = _keyword_key(wanted[0])
    with _lock:
        d = load()
        rs = list(d.get("rows") or [])
        target = None
        for i, x in enumerate(rs):
            if str(x.get("id") or "") == rid:
                target = x
                rs.pop(i)
                break
        if target is None:
            return {"ok": False, "error": "stock row nahi mila"}
        current = _keywords_from_row(target)
        keep = [kw for kw in current if _keyword_key(kw) != target_key]
        if len(keep) == len(current):
            return {"ok": False, "error": "ye keyword row me nahi hai"}
        if not keep:
            return {"ok": False,
                    "error": "kam se kam ek keyword stock row me rehna chahiye"}
        target["keywords"] = keep
        target["keyword"] = keep[0]
        target.update(_baseline(keep))
        target["updated_at"] = _stamp()
        rs.append(target)
        save({"rows": rs})
        return {"ok": True, "row": _enrich_row(target),
                "removed": wanted[0]}


def delete_row(rid):
    """Row delete."""
    rid = str(rid or "").strip()
    with _lock:
        d = load()
        rs = list(d.get("rows") or [])
        keep = [x for x in rs if str(x.get("id") or "") != rid]
        if len(keep) == len(rs):
            return {"ok": False, "error": "row nahi mila"}
        save({"rows": keep})
        return {"ok": True, "deleted": rid}


# ── DEMAND (live order counts per keyword) ─────────────────────────────────
_DEMAND_CACHE = {"key": None, "at": 0.0, "map": {}}
DEMAND_TTL = 45          # seconds


def _item_name(s):
    return str(s.get("item_names") or "").strip()


def _demand_map():
    """shipment_id -> {name, status, price, pincode} (items map included)."""
    key = "d"
    with _lock:
        if (_DEMAND_CACHE["key"] == key
                and (time.time() - _DEMAND_CACHE["at"]) < DEMAND_TTL):
            return _DEMAND_CACHE["map"]
    out = {}
    try:
        from core import store
        store.load()
        for s in store.all_shipments():
            sid = str(s.get("shipment_id") or "")
            if not sid:
                continue
            nm = _item_name(s)
            if not nm:
                # kuch shipment rows me item_names nahi hota - items table
                # se full row se bhar lo (stock keyword matching ke liye).
                try:
                    full = store.get_full(sid) or {}
                    nm = _item_name(full)
                    if not nm and full.get("total_price") is None:
                        price = _clean_num(s.get("total_price"), 0)
                    else:
                        price = _clean_num(full.get("total_price"),
                                           _clean_num(s.get("total_price"), 0))
                except Exception:
                    price = _clean_num(s.get("total_price"), 0)
            else:
                price = _clean_num(s.get("total_price"), 0)
            out[sid] = {
                "name": nm,
                "status": str(s.get("status") or ""),
                "status_group": str(s.get("status_group") or ""),
                "price": price,
                "pincode": str(s.get("delivery_pincode") or ""),
            }
    except Exception:
        out = {}
    with _lock:
        _DEMAND_CACHE.update({"key": key, "at": time.time(), "map": out})
    return out


def demand_for_keywords(keywords, only_active=True):
    """Multiple keywords ke against live order counts (order-wise unique).

    Returns:
      {"keyword", "keywords", "total", "pending", "dispatched", "delivered",
       "cancelled", "cod", "orders": [{sid, name, status, price,
       matched_keywords}], "per_keyword": {kw: counts}}

    Ek order multiple keywords se match ho to bhi aggregate count me ek hi
    baar aata hai. `per_keyword` debugging/UI ke liye individual breakdown
    deta hai.
    """
    kws = normalize_keywords(keywords)
    out = {"keyword": kws[0] if kws else "", "keywords": list(kws),
           "total": 0, "pending": 0, "dispatched": 0,
           "delivered": 0, "cancelled": 0, "cod": 0.0, "orders": [],
           "per_keyword": {}}
    if not kws:
        return out
    per = {}
    for kw in kws:
        per[kw] = {"keyword": kw, "total": 0, "pending": 0,
                   "dispatched": 0, "delivered": 0, "cancelled": 0,
                   "cod": 0.0, "orders": []}
    dm = _demand_map()
    for sid, rec in dm.items():
        nm = rec.get("name") or ""
        if not nm:
            continue
        matched = [kw for kw in kws if phrasematch.hit(nm, kw)]
        if not matched:
            continue
        st = (rec.get("status") or "").lower()
        sg = (rec.get("status_group") or "").lower()
        blob = (st + " " + sg)
        price = rec.get("price") or 0
        if "cancel" in blob or "rto" in blob or "return" in blob:
            group = "cancelled"
        elif "deliver" in blob and "undeliver" not in blob:
            group = "delivered"
        elif any(x in blob for x in ("in transit", "transit", "manifest",
                                     "shipped", "dispatch", "out for",
                                     "delivery attempt", "expected",
                                     "pickup", "pick up")):
            group = "dispatched"
        else:
            group = "pending"

        # Aggregate: matching order one hi order hai, multiple keyword
        # hone par bhi double-count nahi hona chahiye.
        out["total"] += 1
        out[group] += 1
        out["cod"] += price
        out["orders"].append({"shipment_id": sid, "name": nm,
                              "status": rec.get("status") or "",
                              "price": price,
                              "matched_keywords": list(matched)})

        # Per-keyword breakdown (is view me order ek keyword ke under hi
        # count hota hai).
        for kw in matched:
            p = per[kw]
            p["total"] += 1
            p[group] += 1
            p["cod"] += price
            p["orders"].append({"shipment_id": sid, "name": nm,
                                "status": rec.get("status") or "",
                                "price": price})
    out["cod"] = round(out["cod"], 2)
    out["orders"].sort(key=lambda x: x.get("shipment_id") or "")
    if len(out["orders"]) > 300:
        out["orders"] = out["orders"][:300]
    for p in per.values():
        p["cod"] = round(p["cod"], 2)
        p["orders"].sort(key=lambda x: x.get("shipment_id") or "")
        if len(p["orders"]) > 300:
            p["orders"] = p["orders"][:300]
    out["per_keyword"] = per
    return out


def demand_for_keyword(keyword, only_active=True):
    """Ek keyword ke against live order counts (legacy helper)."""
    out = demand_for_keywords([keyword], only_active=only_active)
    out["keyword"] = _clean_keyword(keyword)
    return out


def _baseline(keywords):
    """Naya stock row / keyword-set change ka live order snapshot."""
    d = demand_for_keywords(keywords)
    return {
        "base_pending": int(d.get("pending") or 0),
        "base_dispatched": int(d.get("dispatched") or 0),
        "base_delivered": int(d.get("delivered") or 0),
        "base_keywords": list(d.get("keywords") or []),
        "base_at": _stamp(),
    }


def _compute(r, d):
    """Stock math - ek hi jagah (summary + availability dono)."""
    qty = _clean_num(r.get("quantity"), 0)
    # baseline se BAAD ke dispatch/delivered orders stock ghataate hain
    disp_new = max(0, int(d.get("dispatched") or 0)
                   - int(r.get("base_dispatched") or 0))
    del_new = max(0, int(d.get("delivered") or 0)
                  - int(r.get("base_delivered") or 0))
    consumed = disp_new + del_new
    remaining = qty - consumed
    # abhi bhi stock chahiye un orders ko (pending = stock abhi gaya nahi)
    open_orders = int(d.get("pending") or 0)
    shortfall = max(0, open_orders - remaining)
    low = remaining <= 0 or shortfall > 0
    lim = _clean_num(r.get("low_stock_limit"), 0)
    if lim and remaining <= lim:
        low = True
    return {
        "qty": qty,
        "consumed": consumed,
        "remaining": remaining,
        "open_orders": open_orders,
        "shortfall": shortfall,
        "low_stock": low,
    }


def summary():
    """Har stock row ke saath live demand + remaining."""
    out = []
    for r in rows():
        kws = _keywords_from_row(r)
        d = demand_for_keywords(kws)
        qty = _clean_num(r.get("quantity"), 0)
        price = _clean_num(r.get("price"), 0)
        m = _compute(r, d)
        rec = dict(r)
        rec.update({
            "keywords": list(kws),
            "keyword": kws[0] if kws else "",
            "keyword_count": len(kws),
            "quantity": qty,
            "price": price,
            "stock_value": round(qty * price, 2),
            "orders_total": d["total"],
            "orders_pending": d["pending"],
            "orders_dispatched": d["dispatched"],
            "orders_delivered": d["delivered"],
            "orders_cancelled": d["cancelled"],
            "orders_cod": d["cod"],
            "consumed": m["consumed"],
            "remaining": m["remaining"],
            "open_orders": m["open_orders"],
            "shortfall": m["shortfall"],
            "low_stock": m["low_stock"],
            "low_stock_limit": _clean_num(r.get("low_stock_limit"), 0),
        })
        out.append(rec)
    out.sort(key=lambda x: str(x.get("item_name") or "").lower())
    return out


def stock_value():
    """Total stock value (quantity * price)."""
    total = 0.0
    for r in rows():
        if r.get("active") is False:
            continue
        total += _clean_num(r.get("quantity"), 0) * _clean_num(r.get("price"), 0)
    return round(total, 2)


# ── STOCK GATE LINK ────────────────────────────────────────────────────────
def match_stock(item_text):
    """Item name se matching manual stock row.

    Row ke koi bhi keyword match ho sakta hai. Returns row ya {}.
    MANUAL stock sheet snapshot se authoritative hai.
    """
    best = {}
    best_len = -1
    for r in rows(active_only=True):
        matched = [kw for kw in _keywords_from_row(r)
                   if phrasematch.hit(item_text or "", kw)]
        if not matched:
            continue
        # lamba matching keyword = better match
        kw = max(matched, key=len)
        if len(kw) > best_len:
            best = dict(r)
            best["matched_keyword"] = kw
            best["matched_keywords"] = matched
            best_len = len(kw)
    return best


def availability(item_text):
    """Manual stock se availability + remaining quantity.

    Returns {"available": True/False/None, "qty": float|None,
             "label": str, "row": row|{}}

    `available = False` jab stock khatam ho YA open (pending) orders ke
    liye stock na bache - tab assignment block hoti hai (stock gate).
    """
    row = match_stock(item_text)
    if not row:
        return {"available": None, "qty": None,
                "label": "not in manual stock", "row": {}}
    kws = _keywords_from_row(row)
    d = demand_for_keywords(kws)
    m = _compute(row, d)
    remaining = m["remaining"]
    ok = remaining > 0 and m["shortfall"] <= 0
    if remaining <= 0:
        label = "out of stock (manual)"
    elif m["shortfall"] > 0:
        label = "stock short by %s (manual)" % int(m["shortfall"])
    else:
        label = "in stock (manual)"
    return {
        "available": ok,
        "qty": m["qty"],
        "remaining": remaining,
        "consumed": m["consumed"],
        "open_orders": m["open_orders"],
        "shortfall": m["shortfall"],
        "label": label,
        "row": row,
        "matched_keyword": row.get("matched_keyword") or "",
        "matched_keywords": list(row.get("matched_keywords") or []),
        "demand": d,
    }
