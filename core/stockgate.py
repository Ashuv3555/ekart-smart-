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

# ⚠️ (12-Dec round-23) USER RULE: "item name match hua toh vo product
#    aayega - hume product match keyword se khelna hai".
#    Multi-product shipment me HAR line item apne keyword se match hoga:
#      * ek shipment me 2+ products -> sab apne-apne keyword se check
#      * sab items available hone hi se shipment assign hoga
#      * item text " | " se join hota hai (comma NAHI - description me
#        comma aa sakta hai, isliye comma se split KABHI nahi)
ITEM_SEP = " | "


def split_item_text(text):
    """Joined item text -> list of individual item names.

    ⚠️ Sirf " | " separator se split (comma description ka hissa ho
    sakta hai - jaise "Glue + Brush Roof, Bat").
    """
    t = str(text or "").strip()
    if not t:
        return []
    parts = [p.strip() for p in t.split(ITEM_SEP)]
    return [p for p in parts if p]


def item_lines_for_ids(ids):
    """{sid: [item_description, ...]} - items table se (batch query).

    ⚠️ (12-Dec) per-item stock check ke liye ASLI line items chahiye -
    joined "item_names" string me ek hi product do baar ho sakta hai
    aur multi-product shipment ka verdict galat ban sakta tha.
    """
    clean = []
    seen = set()
    for x in (ids or []):
        s = str(x or "").strip()
        if s and s not in seen:
            seen.add(s)
            clean.append(s)
    out = {}
    if not clean:
        return out
    try:
        from core import sq
    except ImportError:                                # direct module import
        from . import sq                                # type: ignore
    try:
        conn = sq.connect(sq.DB_FILE)
    except Exception:
        return out
    for i in range(0, len(clean), 400):
        part = clean[i:i + 400]
        qs = ",".join("?" for _ in part)
        try:
            for r in conn.execute(
                    "SELECT shipment_id, item_description FROM items "
                    "WHERE shipment_id IN (%s) ORDER BY shipment_id, item_key"
                    % qs, part):
                sid = str(r[0] or "")
                nm = str(r[1] or "").strip()
                if not sid:
                    continue
                lst = out.setdefault(sid, [])
                if nm and nm not in lst:
                    lst.append(nm)
        except Exception:
            continue
    return out


def check_items(item_names, items=None, idx=None):
    """Multiple line items -> stock verdict (SAARE items available hone
    chahiye).

    ⚠️ (12-Dec round-23) user rule - shipment tabhi assign ho jab uska
    har product hamare paas stock me available ho. Pehle joined string
    ek saath check hoti thi (multi-product me galat verdict ban sakta
    tha - ek item in stock, doosra unknown).
    """
    lst = []
    for x in (item_names or []):
        nm = str(x or "").strip()
        if nm and nm not in lst:
            lst.append(nm)
    if items is None or idx is None:
        items, idx = _items()
    if not lst:
        # ⚠️ Koi line item nahi -> check_item("") ko hi delegate karo
        #    (policy / custom override ek hi jagah se aata hai).
        c = check_item("", items=items, idx=idx)
        c["items"] = []
        c["blocked_items"] = []
        return c
    allp = []
    bad = []
    for nm in lst:
        c = check_item(nm, items=items, idx=idx)
        allp.extend(c.get("products") or [])
        if not c["ok"]:
            bad.append({"item": nm, "reason": c.get("reason"),
                        "label": c.get("label")})
    if bad:
        return {"ok": False, "reason": bad[0]["reason"],
                "label": bad[0]["label"], "available": False,
                "products": allp, "items": lst, "blocked_items": bad}
    return {"ok": True, "reason": "", "label": "in stock", "available": True,
            "products": allp, "items": lst, "blocked_items": []}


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

    ⚠️ (12-Dec round-23) PER-ITEM check - har line item apne keyword se
    match hota hai; shipment tabhi allowed hai jab SAARE items stock me
    available hon (multi-product shipment ka galat verdict nahi hoga).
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
    # ⚠️ (12-Dec) ASLI line items (items table) - joined string nahi.
    _ids = [str(r.get("shipment_id") or "").strip()
            for r in (rows or []) if r.get("shipment_id")]
    lines_map = item_lines_for_ids(_ids) if _ids else {}
    ok_rows = []
    blocked = []
    for r in rows or []:
        sid = str(r.get("shipment_id") or "").strip()
        lines = list(lines_map.get(sid) or [])
        if not lines:
            txt = r.get(item_key)
            if txt is None:
                txt = r.get("item_names") or r.get("item") or ""
            lines = split_item_text(txt)
        c = check_items(lines, items=items, idx=idx)
        if c["ok"]:
            ok_rows.append(r)
        else:
            rr = dict(r)
            rr["_stock_reason"] = c["reason"]
            rr["_stock_label"] = c["label"]
            rr["_stock_available"] = c["available"]
            rr["_stock_items"] = c.get("items") or []
            rr["_stock_blocked_items"] = c.get("blocked_items") or []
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
    # ⚠️ (12-Dec) per-item line items (items table) - joined string nahi.
    lines_map = item_lines_for_ids(ids)
    ok = []
    blocked = []
    for sid in ids:
        lines = list(lines_map.get(sid) or [])
        if not lines:
            lines = split_item_text(imap.get(sid) or "")
        c = check_items(lines, items=items, idx=idx)
        if c["ok"]:
            ok.append(sid)
        else:
            blocked.append({"shipment_id": sid,
                            "item": imap.get(sid) or "",
                            "_stock_reason": c["reason"],
                            "_stock_label": c["label"],
                            "_stock_items": c.get("items") or [],
                            "_stock_blocked_items": c.get("blocked_items") or []})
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
