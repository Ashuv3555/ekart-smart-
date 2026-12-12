"""PINCODE CHANGE WATCH (10-Dec-2026) - area rule har status change par.

USER RULE (10-Dec):
    "all shipments ka status change hota hai; order cancel ya update hone par
     pincode bhi change ho sakta hai; agar pincode change hua hai aur naya
     pincode delivery boy ke area me NAHI hai, to order us delivery boy se
     HAT jana chahiye (rules wise)."

Is module ka kaam:
    * har status change par shipment ka CURRENT pincode + hub dekho
      (TMS / local store se - koi sheet read nahi)
    * assigned delivery boy ka AREA (admin ke Routes & Areas -
      private/dp_areas.json) aur HUB ownership check karo
    * area mismatch -> delivery boy assignment HATA do
      (telecaller assignment chalti rahegi - out-of-stock wala hi rule)
    * assignment record me pincode baseline store karo (change detect +
      audit ke liye)

DATA SOURCES (sab local):
    area  : core/dpareas.py  -> pincode -> DP (admin ke area, PRIMARY)
            core/leads.py   -> one-time imported snapshot (SECONDARY)
    hub   : core/ops.py     -> hub -> DP (Routes & Areas card 3)

RULE DETAIL:
    * area map khaali hai (admin ne area define nahi kiya) -> check SKIP
      (koi order galti se na nikle)
    * naya pincode DP ke area me hai          -> assignment theek (retain)
    * ya shipment ka HUB us DP ka hai         -> assignment theek (retain)
    * warna                                 -> delivery boy HATA do
    * "delivered" status par removal nahi (delivery ho chuki hai - history
      nahi badalni chahiye) - sirf baseline update hota hai
"""
import re

try:
    from core import dpareas, isttime, leads, ops, store
except ImportError:                     # direct module import
    from . import dpareas, isttime, leads, ops, store  # type: ignore

# jin status par delivery boy hatana nahi hai (delivery complete)
NO_REMOVE_STATUS = ("delivered", "delivery_confirmed", "succeeded")


def _norm_mobile(m):
    """10-digit mobile (91 prefix hata kar)."""
    m = re.sub(r"\D", "", str(m or ""))
    if len(m) == 12 and m.startswith("91"):
        m = m[2:]
    return m if len(m) == 10 else ""


def _norm_pin(p):
    """Pincode normalize (digits only, 6 digit - Indian pincode)."""
    p = re.sub(r"\D", "", str(p or ""))
    if len(p) > 6:
        p = p[:6]
    return p


def _norm_hub(h):
    """Hub name normalize (case/space insensitive)."""
    return re.sub(r"\s+", " ", str(h or "").strip().lower())


def area_owners():
    """pincode -> DP mobile (admin area = primary, one-time snapshot secondary)."""
    out = {}
    # 1) one-time imported sheet snapshot (SECONDARY - admin ne import kiya)
    try:
        snap = leads._read_pinmap_file() or {}
        for pin, rec in snap.items():
            mob = rec.get("mobile") if isinstance(rec, dict) else rec
            mob = _norm_mobile(mob)
            pin = _norm_pin(pin)
            if pin and mob:
                out[pin] = mob
    except Exception:
        pass
    # 2) admin ke area (PRIMARY - hamesha fresh, admin editable)
    try:
        for pin, mob in (dpareas.pincode_map() or {}).items():
            pin = _norm_pin(pin)
            mob = _norm_mobile(mob)
            if pin and mob:
                out[pin] = mob
    except Exception:
        pass
    return out


def hub_owners():
    """hub -> DP mobile (Routes & Areas card 3)."""
    out = {}
    try:
        for hub, rec in (ops.hubs_map() or {}).items():
            hub = _norm_hub(hub)
            mob = _norm_mobile((rec or {}).get("dp"))
            if hub and mob:
                out[hub] = mob
    except Exception:
        pass
    return out


def current_pincode(sid):
    """(pincode, hub) - shipment ka CURRENT pincode (TMS/store se).

    delivery_pincode pehle (TMS cancel/update par yehi field badalta hai),
    detail (customer record) fallback.
    """
    pin = ""
    hub = ""
    try:
        s = store.get(sid) or {}
        pin = _norm_pin(s.get("delivery_pincode"))
        hub = _norm_hub(s.get("delivery_hub"))
    except Exception:
        s = {}
    if not pin:
        try:
            d = store.detail(sid) or {}
            pin = _norm_pin(d.get("pincode"))
            if not hub:
                hub = _norm_hub(d.get("hub_display_name"))
        except Exception:
            pass
    return pin, hub


def shipment_status(sid):
    """Shipment ka app-level status (ops status map se)."""
    try:
        rec = (ops.status_map() or {}).get(str(sid or "").strip()) or {}
        st = str(rec.get("status") or "").strip().lower()
        if st:
            return st
    except Exception:
        pass
    try:
        s = store.get(sid) or {}
        return str(s.get("status") or "").strip().lower()
    except Exception:
        return ""

def revalidate(ids, by="system", status="", source="status-change"):
    """Pincode-area rule apply karo (status change ke baad).

    Returns: {ok, checked, changed, removed, kept, removed_ids, details}
    """
    ids = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": True, "checked": 0, "changed": 0, "removed": 0,
                "kept": 0, "skipped": "no tracking IDs"}
    owners = area_owners()
    if not owners:
        # ⚠️ Admin ne koi area define nahi kiya - judge nahi kar sakte.
        #    (koi order galti se na nikle)
        return {"ok": True, "checked": 0, "changed": 0, "removed": 0,
                "kept": 0, "skipped": "no DP areas configured"}
    hubs = hub_owners()
    # DP jin ka koi area save hi nahi hai - unke liye judge nahi kar sakte
    # (nahi to round-robin fallback assign ke baad har status change par
    #  order hat jaata - churn).
    try:
        dp_has_area = set((dpareas.area_map() or {}).keys())
    except Exception:
        dp_has_area = set()
    now = isttime.stamp()
    checked = changed = removed = kept = 0
    delivered_kept = 0
    no_area_kept = 0
    hub_kept = 0
    removed_ids = []
    details = []
    with leads.assignment_lock():
        a = leads.assignments()
        dirty = False
        for sid in ids:
            rec = a.get(sid)
            if not isinstance(rec, dict):
                continue
            dp = _norm_mobile(rec.get("dp"))
            if not dp:
                continue
            pin, hub = current_pincode(sid)
            if not pin:
                continue                    # pincode unknown - judge nahi
            checked += 1
            old_pin = str(rec.get("pincode") or "").strip()
            if old_pin and old_pin != pin:
                changed += 1
            owner = _norm_mobile(owners.get(pin))
            hub_dp = _norm_mobile(hubs.get(hub))
            st = str(status or "").strip().lower().replace(" ", "_") \
                or shipment_status(sid).replace(" ", "_")
            keep = False
            # ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment
            #    SIRF pincode se hoti hai - hub-wise assignment ab nahi
            #    banta, isliye hub DP ko "legit" rakhna BAND (warna purane
            #    hub-based assignments zindagi chalte rehte).
            if hub_dp and dp == hub_dp:
                hub_kept += 1
            if dp_has_area and dp not in dp_has_area:
                keep = True               # DP ka area hi nahi - judge nahi
                no_area_kept += 1
            elif dp == owner:
                keep = True               # pincode DP ke area me hai
            if keep:
                # assignment theek hai - baseline update
                kept += 1
                if old_pin != pin:
                    rec["pincode"] = pin
                    rec["pincode_changed_at"] = now
                    rec["pincode_from"] = old_pin
                    dirty = True
                continue
            if st in NO_REMOVE_STATUS:
                # delivery ho chuki hai - assignment history nahi badalni
                # chahiye, sirf baseline update
                delivered_kept += 1
                kept += 1
                if old_pin != pin:
                    rec["pincode"] = pin
                    rec["pincode_changed_at"] = now
                    rec["pincode_from"] = old_pin
                    dirty = True
                continue
            # ⚠️ RULE: naya pincode DP ke area me nahi hai -> order hat jao
            rec["dp"] = ""
            rec["dp_removed_from"] = dp
            rec["dp_removed_at"] = now
            rec["dp_removed_by"] = str(by or "")
            rec["dp_removed_reason"] = (
                "pincode %s -> %s: new pincode is not in the delivery boy's "
                "area" % (old_pin or "-", pin))
            rec["pincode"] = pin
            rec["pincode_changed_at"] = now
            if old_pin:
                rec["pincode_from"] = old_pin
            dirty = True
            removed += 1
            removed_ids.append(sid)
            details.append({"tracking_id": sid, "dp_removed": dp,
                            "old_pincode": old_pin, "new_pincode": pin,
                            "area_owner": owner, "hub": hub, "hub_dp": hub_dp,
                            "tc_kept": str(rec.get("tc") or ""),
                            "status": st})
        if dirty:
            leads.save_assignments(a)
    if removed_ids:
        try:
            leads.log_assignment("dp_removed_pincode", removed_ids, dp="", tc="",
                                 by=by,
                                 note="pincode changed - delivery boy removed "
                                      "(not in the DP area)",
                                 source="pincode_change", count=len(removed_ids))
        except Exception:
            pass
    return {"ok": True, "checked": checked, "changed": changed,
            "removed": removed, "kept": kept,
            "delivered_kept": delivered_kept,
            "no_area_kept": no_area_kept,
            "hub_kept": hub_kept,
            "removed_ids": removed_ids[:100], "details": details[:50],
            "areas": len(owners), "source": source}
