"""BULK ASSIGN - ek saath 100 / 500 shipments par delivery boy + telecaller.

Pehle Advance Filter chala kar hi assignment hota tha. Ab list view me
multi-select karke ek click me assign ho jaata hai.

Rules (Advance Filter wahi):
  * DP   -> HUB-wise (Routes & Areas card 3) > PINCODE-wise > route order
  * TC   -> EQUAL distribution (sabse kam load wala telecaller)
  * DP capacity limit (core/capacity.py) - limit cross ho gayi to agla DP

`keep_tc=True` - jis lead par telecaller pehle se hai usko wahi telecaller
milega (calls chal rahi hain to disturb nahi hoti).
"""
try:
    from core import advance, leads, store
    from core import isttime
except ImportError:                     # direct module import
    from . import advance, leads, store  # type: ignore
    from . import isttime  # type: ignore


def _rows_for(ids):
    store.load()
    by_id = store.load().get("by_id") or {}
    rows = []
    for sid in ids:
        sid = str(sid or "").strip()
        if not sid:
            continue
        s = by_id.get(sid) or {}
        pin = str(s.get("delivery_pincode") or "").strip()
        rows.append({"shipment_id": sid, "pincode": pin,
                     "hub": s.get("delivery_hub") or "",
                     "item": s.get("item_names") or "",
                     "cod": s.get("total_price") or 0})
    return rows


def preview(ids, dp=None, tc=None):
    """Assign hone se pehle ka diff (kya badlega)."""
    rows = _rows_for(ids)
    a = leads.assignments()
    dp_now = {}
    tc_now = {}
    for r in rows:
        rec = a.get(r["shipment_id"]) or {}
        dp_now[r["shipment_id"]] = rec.get("dp") or ""
        tc_now[r["shipment_id"]] = rec.get("tc") or ""
    pm = advance.pincode_dp_map()
    new_dp = {}
    new_tc = {}
    for r in rows:
        sid = r["shipment_id"]
        want_dp = str(dp or "").strip()
        if not want_dp:
            # ⚠️ (12-Dec round-23) STRICT: preview bhi pincode-only rule
            #    follow karta hai (hub fallback BAND).
            want_dp = pm.get(r.get("pincode") or "") or ""
        new_dp[sid] = want_dp or dp_now.get(sid) or ""
        new_tc[sid] = str(tc or "").strip() or tc_now.get(sid) or ""
    changed_dp = [s for s in new_dp if new_dp[s] and new_dp[s] != dp_now.get(s)]
    changed_tc = [s for s in new_tc if new_tc[s] and new_tc[s] != tc_now.get(s)]
    already = len([r["shipment_id"] for r in rows
                   if dp_now.get(r["shipment_id"]) and
                   tc_now.get(r["shipment_id"])])
    return {"ok": True, "total": len(rows),
            "dp_change": len(changed_dp), "tc_change": len(changed_tc),
            "already_assigned": already,
            "sample": [{"shipment_id": r["shipment_id"],
                        "dp_now": dp_now.get(r["shipment_id"]),
                        "dp_new": new_dp.get(r["shipment_id"]),
                        "tc_now": tc_now.get(r["shipment_id"]),
                        "tc_new": new_tc.get(r["shipment_id"])}
                       for r in rows[:20]]}


def assign(ids, dp=None, tc=None, by="admin", keep_tc=True, note=""):
    """Selected tracking IDs par DP / TC assign karo.

    dp="" aur tc="" (auto) -> hub-wise / pincode-wise / equal distribution
    dp="<mobile>"          -> sab par wahi delivery boy
    tc="<mobile>"          -> sab par wahi telecaller

    ⚠️ STOCK GATE (06-Dec): out-of-stock order ko delivery boy NAHI
       milega (core/stockgate.py). Sirf wahi assign hota hai jiska
       product Master Data 'products' tab me IN STOCK hai.
    """
    ids = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "Select at least one shipment"}
    rows = _rows_for(ids)
    if not rows:
        return {"ok": False, "error": "No matching shipments"}
    # ⚠️ (09-Dec) BUG FIX: DP/TC mobile NORMALIZE nahi hota tha -
    #    "+91 98765 43210" ya "919876543210" jaisa likha gaya to
    #    assignments.json me wahi raw value chala jata tha. Usi DP ko
    #    labels/capacity/pincode-map sab NORMALIZED form me dhoondhte
    #    hain -> labels "No labels found", capacity limit apply nahi,
    #    auto-assign galat DP ko. `leads.assign` pehle se normalize
    #    karta hai - ab yahi.
    dp = leads._norm_mobile(dp)
    tc = leads._norm_mobile(tc)

    # ── STOCK GATE ────────────────────────────────────────────────────────
    blocked = []
    gate_error = ""
    if dp:
        try:
            from core import stockgate
            ok_rows, blocked = stockgate.gate_rows(rows, item_key="item")
            rows = ok_rows
        except Exception as e:
            # ⚠️ (09-Dec) BUG FIX - FAIL OPEN! Pehle exception par
            #    `blocked = []` ho jata tha (rows filter bhi nahi hote
            #    the) -> out-of-stock order bhi delivery boy ko assign
            #    ho jata tha. Ab FAIL CLOSED.
            gate_error = "%s: %s" % (type(e).__name__, str(e)[:120])
            blocked = []
            for _r in (rows or []):
                _rr = dict(_r)
                _rr["_stock_reason"] = "stock gate error"
                _rr["_stock_label"] = gate_error
                _rr["_stock_available"] = None
                blocked.append(_rr)
            rows = []
    blocked_by = {}
    for _b in blocked:
        _k = _b.get("_stock_reason") or "blocked"
        blocked_by[_k] = blocked_by.get(_k, 0) + 1
    # ⚠️ Out-of-stock order ka PURANA delivery boy hatao (user rule)
    stock_unassigned = 0
    if blocked:
        try:
            from core import stockgate
            stock_unassigned = (stockgate.unassign_blocked(blocked, by=by)
                                or {}).get("removed") or 0
        except Exception:
            stock_unassigned = 0

    if dp or tc:
        # manual assignment - ek hi write
        # ⚠️ (09-Dec) shared assignment lock (lost-update fix)
        with leads.assignment_lock():
            a = leads.assignments()
            now = time_stamp()
            done = []
            for r in rows:
                sid = r["shipment_id"]
                rec = a.get(sid) or {}
                if dp:
                    rec["dp"] = dp
                if tc:
                    rec["tc"] = tc
                rec["at"] = now
                rec["by"] = by
                if note:
                    rec["note"] = note
                a[sid] = rec
                done.append(sid)
            leads.save_assignments(a)
        try:
            leads.log_assignment("assign", done, dp=dp, tc=tc, by=by,
                                 note=note, source="manual")
        except Exception:
            pass
        return {"ok": True, "assigned": len(rows), "dp": dp, "tc": tc,
                "mode": "manual",
                "stock_blocked": len(blocked),
                "stock_blocked_by": blocked_by,
                "stock_unassigned": stock_unassigned,
                "stock_blocked_sample": blocked[:10]}

    # auto: ⚠️ (12-Dec round-23) STRICT RULE - delivery-boy assignment
    # SIRF pincode map se + stock gate se. HUB-wise DP aur route-order
    # round-robin fallback dono BAND (pincode rule toot'ta tha).
    # `advance.assign_rows()` pincode map resolve karta hai aur stock
    # gate already upar laga hai.
    pm = advance.pincode_dp_map()
    dps = advance._dp_list()
    out = advance.assign_rows(rows, by=by, keep_tc=keep_tc)
    # capacity limit - limit cross par doosre DP par shift BAND hai
    # (12-Dec strict rule - pincode rule toot'ta tha)
    cap = out.get("capacity") or {}
    return {"ok": True, "assigned": out.get("assigned") or len(rows),
            "mode": "auto", "dp_split": out.get("dp_split") or {},
            "tc_split": out.get("tc_split") or {},
            "pincode_hits": out.get("pincode_hits") or 0,
            "missing_pincode": out.get("missing_pincode") or 0,
            "stock_blocked": out.get("stock_blocked") or len(blocked),
            "stock_blocked_by": out.get("stock_blocked_by") or blocked_by,
            "capacity": cap}


def time_stamp():
    # ⚠️ (09-Dec) IST
    return isttime.stamp()
