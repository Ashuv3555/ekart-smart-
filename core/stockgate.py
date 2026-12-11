"""STOCK GATE - out-of-stock order ko delivery boy assign mat karo.

RULE (06-Dec, user confirm): delivery boy sirf un orders ko milega jinka
product Master Data 'products' tab me IN STOCK hai (C column = yes).

  available == True   -> assign karo
  available == False  -> BLOCK ("stock me nahi hai")
  available == None   -> BLOCK ("stock pata nahi" / "product list me nahi")

Policy env var se badal sakta hai (future me rule soft karna ho to):
  EKART_ASSIGN_STOCK_POLICY=strict             (default - sirf 'yes')
  EKART_ASSIGN_STOCK_POLICY=block_not_available (sirf 'no' wale block)
  EKART_ASSIGN_STOCK_POLICY=off                 (gate band - assign sab)

⚠️ SAFETY: agar product list hi KHAALI hai (sheet fail / cache khaali /
   offline) to gate CHALEGA nahi - warna koi bhi assignment na ho sake.
   Sirf tab block karte hain jab stock data available hai.
"""
import os
import time

try:
    from core import products
    from core import isttime
except ImportError:                                  # direct module import
    from . import products                            # type: ignore
    from . import isttime                             # type: ignore

POLICY = (os.environ.get("EKART_ASSIGN_STOCK_POLICY", "strict")
          or "strict").strip().lower()

_IDX_CACHE = {"at": 0.0, "items": None, "idx": None}
_IDX_TTL = int(os.environ.get("EKART_STOCK_IDX_TTL", "120"))

REASON = {
    "out_of_stock": "product out of stock",
    "unknown_stock": "stock status unknown (products sheet me blank)",
    "not_in_list": "product Master Data list me nahi hai",
    "no_item": "order me item name nahi hai",
    # ⚠️ (09-Dec) naya - product list hi available nahi hai.
    "no_data": "product list unavailable (Master Data padhi nahi ja saki)",
}


def policy():
    return POLICY


def _unknown_allowed():
    """Relaxed policy me unknown (blank item / list unavailable) allowed hai."""
    return POLICY == "block_not_available"


def _items():
    """(items, idx) - cached 120 s (index banane me time lagta hai)."""
    now = time.time()
    if (_IDX_CACHE["at"] and now - _IDX_CACHE["at"] < _IDX_TTL
            and _IDX_CACHE["items"] is not None):
        return _IDX_CACHE["items"], _IDX_CACHE["idx"]
    items = products.products()
    idx = products._index(items) if items else []
    _IDX_CACHE["at"] = now
    _IDX_CACHE["items"] = items
    _IDX_CACHE["idx"] = idx
    return items, idx


def check_item(item_text, items=None, idx=None):
    """Item name -> {ok, reason, label, available, products}

    `ok=True` matlab is order ko delivery boy assign ho sakta hai.

    ⚠️ (09-Dec) STRICT RULE fix - user ka rule: "sirf C='Yes' wale
       assign ho; unknown / blank / not-in-list BLOCKED".
       Pehle do cases galat the:
         * item name BLANK tha -> ok=True (assign ho jata tha)
         * product list KHAALI thi (sheet down) -> ok=True (sab assign)
       Ab dono BLOCK hote hain (relaxed policy `block_not_available`
       me allowed rahte hain - wo policy admin ne khud set ki ho).
    """
    if POLICY == "off":
        return {"ok": True, "reason": "", "label": "gate off",
                "available": None, "products": []}
    t = str(item_text or "").strip()
    if not t:
        # ⚠️ Item name hi nahi hai - matlab product pata hi nahi hai ->
        #    user ke strict rule ke hisaab se BLOCK (REASON["no_item"]
        #    pehle define tha par KABHI use nahi hua tha!).
        if _unknown_allowed():
            return {"ok": True, "reason": "", "label": "no item name",
                    "available": None, "products": []}
        return {"ok": False, "reason": REASON["no_item"],
                "label": "no item name", "available": None, "products": []}
    # ⚠️ (10-Dec round-14) MANUAL STOCK = HIGHEST PRIORITY.
    #    User ka apna stock entry (core/stock.py) sheet snapshot se ZYADA
    #    fresh hai - keyword exact whole-word/phrase match hota hai.
    #    Stock khatam -> BLOCK (out of stock).
    #    NOTE: ye sheet data se PEHLE check hota hai - sheet down ho tab
    #    bhi manual stock se assignment chalega.
    try:
        from core import stock as _mstock
        _mv = _mstock.availability(t)
        if _mv.get("row"):
            if _mv.get("available") is True:
                return {"ok": True, "reason": "", "label": "in stock (manual)",
                        "available": True,
                        "qty": _mv.get("qty"),
                        "remaining": _mv.get("remaining"),
                        "products": [{"keyword": (_mv.get("matched_keyword")
                                                 or _mv["row"].get("keyword")),
                                      "key": (_mv.get("matched_keyword")
                                              or _mv["row"].get("keyword")),
                                      "keywords": _mv["row"].get("keywords") or [],
                                      "category": "manual stock",
                                      "available": True,
                                      "qty": _mv.get("qty"),
                                      "note": "manual"}]}
            return {"ok": False, "reason": REASON["out_of_stock"],
                    "label": "out of stock (manual)",
                    "available": False,
                    "qty": _mv.get("qty"),
                    "remaining": _mv.get("remaining"),
                    "products": [{"keyword": (_mv.get("matched_keyword")
                                             or _mv["row"].get("keyword")),
                                  "key": (_mv.get("matched_keyword")
                                          or _mv["row"].get("keyword")),
                                  "keywords": _mv["row"].get("keywords") or [],
                                  "category": "manual stock",
                                  "available": False,
                                  "qty": _mv.get("qty"),
                                  "note": "manual"}]}
    except Exception:
        pass
    if items is None or idx is None:
        items, idx = _items()
    if not items:
        # ⚠️ stock data hi nahi hai - strict policy me BLOCK (fail closed).
        if _unknown_allowed():
            return {"ok": True, "reason": "", "label": "stock data unavailable",
                    "available": None, "products": []}
        return {"ok": False, "reason": REASON["no_data"],
                "label": "stock data unavailable",
                "available": None, "products": []}
    av = products.availability(t, items=items, idx=idx)
    a = av.get("available")
    if a is True:
        return {"ok": True, "reason": "", "label": "in stock",
                "available": True, "products": av.get("products") or []}
    if a is False:
        r = (REASON["out_of_stock"] if POLICY == "strict"
             else REASON["out_of_stock"])
        return {"ok": False, "reason": r, "label": "not available",
                "available": False, "products": av.get("products") or []}
    # None -> ya to match hi nahi, ya matched product ka stock blank
    ms = av.get("products") or []
    r = REASON["unknown_stock"] if ms else REASON["not_in_list"]
    if POLICY == "block_not_available":
        # relaxed policy - unknown allowed
        return {"ok": True, "reason": "", "label": av.get("label") or "",
                "available": None, "products": ms}
    return {"ok": False, "reason": r, "label": av.get("label") or "",
            "available": None, "products": ms}


def gate_rows(rows, item_key="item", items=None, idx=None):
    """Rows -> (allowed_rows, blocked_rows)

    blocked row me "_stock_reason" aur "_stock_label" add hote hain.
    """
    if POLICY == "off":
        return list(rows or []), []
    if items is None or idx is None:
        items, idx = _items()
    if not items:
        # ⚠️ (09-Dec) product list unavailable -> strict policy me SAB
        #    block (fail closed). Pehle sab allow ho jate the.
        if _unknown_allowed():
            return list(rows or []), []
        blocked = []
        for r in rows or []:
            rr = dict(r)
            rr["_stock_reason"] = REASON["no_data"]
            rr["_stock_label"] = "stock data unavailable"
            rr["_stock_available"] = None
            blocked.append(rr)
        return [], blocked
    ok_rows = []
    blocked = []
    for r in rows or []:
        item = r.get(item_key)
        if item is None:
            item = r.get("item_names") or r.get("item") or ""
        c = check_item(item, items=items, idx=idx)
        if c["ok"]:
            ok_rows.append(r)
        else:
            rr = dict(r)
            rr["_stock_reason"] = c["reason"]
            rr["_stock_label"] = c["label"]
            rr["_stock_available"] = c["available"]
            blocked.append(rr)
    return ok_rows, blocked


def items_for_ids(ids):
    """Tracking IDs -> {sid: item_names} (store se)."""
    out = {}
    try:
        from core import store
        store.load()
        by_id = (store.load() or {}).get("by_id") or {}
    except Exception:
        by_id = {}
    for sid in ids or []:
        sid = str(sid or "").strip()
        if not sid:
            continue
        s = by_id.get(sid) or {}
        item = s.get("item_names") or ""
        if not item:
            try:
                s2 = store.get_full(sid) or {}
                item = s2.get("item_names") or ""
            except Exception:
                item = ""
        out[sid] = item
    return out


def gate_ids(ids, item_key="item"):
    """IDs -> (allowed_ids, blocked_rows)"""
    ids = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    if POLICY == "off":
        return ids, []
    items, idx = _items()
    if not items:
        # ⚠️ (09-Dec) product list unavailable -> strict policy me SAB
        #    block (fail closed). Pehle sab allow ho jate the.
        if _unknown_allowed():
            return ids, []
        blocked = [{"shipment_id": sid, "item": "",
                    "_stock_reason": REASON["no_data"],
                    "_stock_label": "stock data unavailable"}
                   for sid in ids]
        return [], blocked
    imap = items_for_ids(ids)
    ok = []
    blocked = []
    for sid in ids:
        c = check_item(imap.get(sid) or "", items=items, idx=idx)
        if c["ok"]:
            ok.append(sid)
        else:
            blocked.append({"shipment_id": sid, "item": imap.get(sid) or "",
                            "_stock_reason": c["reason"],
                            "_stock_label": c["label"]})
    return ok, blocked


def summarize(blocked):
    """Blocked rows -> counts by reason (UI message ke liye)."""
    by = {}
    for b in blocked or []:
        k = b.get("_stock_reason") or "blocked"
        by[k] = by.get(k, 0) + 1
    return by


def unassign_blocked_in(a, blocked, by="admin"):
    """Blocked (out-of-stock) orders ka delivery boy HATAO - DIKHAYE GAYE
    assignments dict ke andar (koi file write NAHI).

    ⚠️ (07-Dec) `unassign_blocked()` alag se `assignments()` padh ke
       dobara save karta tha -> 2 file writes + beech me kisi aur writer
       ka change overwrite ho jata tha (lost update) + test me flaky
       result. Is liye `auto_assign` me same dict me hi hata dete hain.

    Returns list of removed shipment IDs.
    """
    ids = [str(b.get("shipment_id") or "").strip()
           for b in (blocked or []) if str(b.get("shipment_id") or "").strip()]
    if not ids or not a:
        return []
    now = isttime.stamp()
    removed = []
    for sid in ids:
        rec = a.get(sid)
        if not rec:
            continue
        if rec.get("dp"):
            rec["dp"] = ""
            removed.append(sid)
        rec["stock_blocked"] = "out of stock"
        rec["stock_blocked_at"] = now
        rec["by"] = by
        a[sid] = rec
    return removed


def unassign_blocked(blocked, by="admin"):
    """Blocked (out-of-stock) orders ka delivery boy HATAO.

    User rule (06-Dec): "purane bhi hata do" - out-of-stock order par
    delivery boy nahi rehna chahiye. Telecaller assignment CHHODI jaati
    hai (calls flow nahi tootni chahiye).

    Returns {removed, ids}
    """
    ids = [str(b.get("shipment_id") or "").strip()
           for b in (blocked or []) if str(b.get("shipment_id") or "").strip()]
    if not ids:
        return {"removed": 0, "ids": []}
    try:
        from core import leads
    except ImportError:
        from . import leads                             # type: ignore
    # ⚠️ (09-Dec) poora read-modify-write SHARED assignment lock ke
    #    andar - warna manual assign beech me aaya to unassign ka
    #    change overwrite ho jata tha (lost update).
    with leads.assignment_lock():
        try:
            a = leads.assignments()
        except Exception:
            return {"removed": 0, "ids": []}
        removed = unassign_blocked_in(a, blocked, by=by)
        if removed:
            try:
                leads.save_assignments(a)
            except Exception:
                return {"removed": 0, "ids": []}
    if removed:
        try:
            leads.log_assignment("stock_unassign", removed, dp="", tc="",
                                 by=by,
                                 note="out of stock - delivery boy removed",
                                 source="stock_gate", count=len(removed))
        except Exception:
            pass
    return {"removed": len(removed), "ids": removed}


def cleanup(ids=None, by="admin", dry_run=False):
    """Out-of-stock orders ke purane delivery-boy assignments hatao.

    Telecaller assignment CHHODI jaati hai (sirf delivery boy hataate hain).
    Har hataane par audit log entry.

    Returns {checked, removed, blocked, by_reason, sample}
    """
    try:
        from core import leads
    except ImportError:
        from . import leads                             # type: ignore
    # ⚠️ (09-Dec) shared assignment lock - poora read-modify-write
    #    atomic (manual assign + auto assign + cleanup ek saath na chale).
    with leads.assignment_lock():
        a = leads.assignments()
        dp_ids = [sid for sid, rec in a.items() if (rec or {}).get("dp")]
        if ids:
            want = set(str(i).strip() for i in ids)
            dp_ids = [s for s in dp_ids if s in want]
        if not dp_ids:
            return {"checked": 0, "removed": 0, "blocked": 0,
                    "by_reason": {}, "sample": []}
        items, idx = _items()
        if not items:
            return {"checked": 0, "removed": 0, "blocked": 0,
                    "by_reason": {}, "sample": [],
                    "error": "product list khaali hai - cleanup skip"}
        imap = items_for_ids(dp_ids)
        blocked = []
        for sid in dp_ids:
            c = check_item(imap.get(sid) or "", items=items, idx=idx)
            if not c["ok"]:
                blocked.append({"shipment_id": sid, "item": imap.get(sid) or "",
                                "_stock_reason": c["reason"],
                                "_stock_label": c["label"]})
        by_reason = summarize(blocked)
        if dry_run or not blocked:
            return {"checked": len(dp_ids), "removed": 0,
                    "blocked": len(blocked), "by_reason": by_reason,
                    "sample": blocked[:20]}
        for b in blocked:
            sid = b["shipment_id"]
            rec = a.get(sid) or {}
            rec["dp"] = ""
            rec["stock_blocked"] = b.get("_stock_reason") or ""
            rec["stock_blocked_at"] = isttime.stamp()
            rec["by"] = by
            a[sid] = rec
        leads.save_assignments(a)
    try:
        leads.log_assignment("stock_unassign",
                             [b["shipment_id"] for b in blocked], dp="",
                             tc="", by=by,
                             note="out of stock - delivery boy removed",
                             source="stock_gate",
                             count=len(blocked))
    except Exception:
        pass
    return {"checked": len(dp_ids), "removed": len(blocked),
            "blocked": len(blocked), "by_reason": by_reason,
            "sample": blocked[:20]}
