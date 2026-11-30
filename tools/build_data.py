"""DATA BUILDER - tracking raw JSON se web-app ke data files banata hai.

Public GitHub repo ke liye SANITIZED data banata hai:
  - customer name / address / phone  -> BAHAR (PII)
  - payment transaction identifiers  -> mask (2 hi records me hain)
Baaki sab operational data (status, hubs, times, items, COD, bag, notes) jaata hai.

Usage:
  python tools/build_data.py --mt <raw_mt.json> --detail <raw_detail.json> --out data
"""
import argparse
import json
import os
import re
import sys
import time
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8", errors="replace") if hasattr(
    sys.stdout, "reconfigure") else None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---- operational fields jo public dataset me jaate hain ------------------
SHIP_FIELDS = [
    "shipment_id", "status", "status_group", "is_delivered", "tier_type",
    "shipment_type", "total_price", "delivery_pincode", "delivery_hub",
    "current_hub", "first_assigned_hub", "first_recieve_hub",
    "first_receive_time", "last_receive_time", "latest_update_time",
    "customer_promise_date", "logistics_promise_date", "promise_date",
    "promise_met", "hours_to_promise", "days_in_transit",
    "hours_since_update", "number_of_attempts", "bag_id", "bag_status",
    "bag_shipments_in_batch", "items_count", "item_names", "item_ids",
    "order_ids", "item_prices", "pay_state", "pay_mode", "pay_vendor",
    "pay_channel", "pay_txn_status", "is_tradein", "is_obd", "cs_notes",
    "hub_notes", "on_hold_by_ops_reason", "on_hold_by_ops_date",
    "reverse_shipment_id", "forward_reverse_type",
]
# payment txn identifiers -> public repo me nahi
TXN_FIELDS = ["pay_txn_id", "pay_txn_time", "pay_amount", "pay_refund"]

# ---- PII fields (private only) ------------------------------------------
PII_FIELDS = ["customer_name", "address1", "address2", "city", "state",
              "pincode", "hub_name", "hub_display_name", "hub_city",
              "hub_address", "zone", "coc_code", "merchant_id",
              "bag_tracking_id", "bag_weight", "bag_source_hub",
              "bag_dest_hub", "bag_current_hub", "event_status",
              "event_desc", "event_location", "event_display_name",
              "event_time", "event_cs_notes", "events", "attributes",
              "number_of_cd_attempts", "number_of_ncd_attempts",
              "is_rto_verification_completed"]


def is_delivered_status(st):
    s = str(st or "").strip().lower()
    if not s or s.startswith("undelivered"):
        return False
    return s == "delivered" or s.startswith("delivered ")


def status_group(st):
    s = str(st or "").strip().lower()
    if not s:
        return "UNKNOWN"
    if is_delivered_status(s):
        return "DELIVERED"
    if s.startswith("undelivered"):
        return "UNDELIVERED"
    if s == "out_for_delivery":
        return "OUT_FOR_DELIVERY"
    if s == "inscan_success":
        return "AT_HUB"
    if s == "expected":
        return "EXPECTED"
    if s.startswith("delivery_update"):
        return "DELIVERY_UPDATE"
    if s.startswith("in transit"):
        return "IN_TRANSIT"
    return s.upper()


def ts(s):
    s = str(s or "").strip()
    if not s:
        return None
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s[:19] if f != "%Y-%m-%d" else s, f))
        except Exception:
            continue
    return None


def pay_of(s):
    rows = s.get("doorstep_payment_details") or []
    if not rows:
        return {k: "" for k in ("pay_state", "pay_mode", "pay_vendor",
                                "pay_channel", "pay_txn_status", "pay_txn_id",
                                "pay_txn_time", "pay_amount", "pay_refund")}
    p0 = rows[0]
    dt = (p0.get("digital_transaction_details") or [{}])[0] or {}
    return {"pay_state": p0.get("state"), "pay_mode": p0.get("mode"),
            "pay_vendor": p0.get("vendor"),
            "pay_channel": dt.get("payment_channel"),
            "pay_txn_status": dt.get("transaction_status"),
            "pay_txn_id": dt.get("transaction_id"),
            "pay_txn_time": dt.get("transaction_time"),
            "pay_amount": dt.get("amount"),
            "pay_refund": dt.get("refund_details")}


def items_of(s):
    it = s.get("shipment_items") or []
    return {
        "items_count": len(it),
        "item_names": " | ".join(str(x.get("item_description") or
                                     x.get("item_type") or "") for x in it),
        "item_ids": ", ".join(str(x.get("item_id") or "") for x in it),
        "order_ids": ", ".join(str(x.get("order_id") or "") for x in it),
        "item_prices": ", ".join(str(x.get("item_price") or "") for x in it),
    }


def build_shipments(mt):
    ship = mt.get("shipments") or {}
    ids = mt.get("ids") or sorted(ship.keys())
    now = time.time()
    bagcount = Counter(s.get("bag_id") for s in ship.values() if s.get("bag_id"))
    out = []
    for tid in ids:
        s = ship.get(tid)
        if not s:
            out.append({"shipment_id": tid, "status": "NOT_FOUND",
                        "status_group": "NOT_FOUND", "is_delivered": "NO"})
            continue
        st = s.get("status")
        pr = s.get("customer_promise_date")
        t_pr, t_up, t_fr = ts(pr), ts(s.get("latest_update_time")), \
            ts(s.get("first_receive_time"))
        r = {
            "shipment_id": tid,
            "status": st,
            "status_group": status_group(st),
            "is_delivered": "YES" if is_delivered_status(st) else "NO",
            "tier_type": s.get("tier_type"),
            "shipment_type": s.get("type"),
            "total_price": s.get("total_price"),
            "delivery_pincode": s.get("delivery_pincode"),
            "delivery_hub": s.get("delivery_hub"),
            "current_hub": s.get("current_hub"),
            "first_assigned_hub": s.get("first_assigned_hub"),
            "first_recieve_hub": s.get("first_recieve_hub"),
            "first_receive_time": s.get("first_receive_time"),
            "last_receive_time": s.get("last_receive_time"),
            "latest_update_time": s.get("latest_update_time"),
            "customer_promise_date": s.get("customer_promise_date"),
            "logistics_promise_date": s.get("logistics_promise_date"),
            "promise_date": pr,
            "promise_met": ("N/A" if not t_pr else
                            ("YES" if now <= t_pr else "NO")),
            "hours_to_promise": ("" if not t_pr else
                                 round((t_pr - now) / 3600.0, 1)),
            "days_in_transit": ("" if not t_fr else
                                round((NOW - t_fr) / 86400.0, 1)),
            "hours_since_update": ("" if not t_up else
                                   round((now - t_up) / 3600.0, 1)),
            "number_of_attempts": s.get("number_of_attempts"),
            "bag_id": s.get("bag_id"),
            "bag_status": s.get("bag_status"),
            "bag_shipments_in_batch": bagcount.get(s.get("bag_id"), 0),
            "is_tradein": s.get("is_tradein"),
            "is_obd": s.get("is_obd"),
            "cs_notes": s.get("cs_notes"),
            "hub_notes": s.get("hub_notes"),
            "on_hold_by_ops_reason": s.get("on_hold_by_ops_reason"),
            "on_hold_by_ops_date": s.get("on_hold_by_ops_date"),
            "reverse_shipment_id": s.get("reverse_shipment_id"),
            "forward_reverse_type": s.get("forward_reverse_type"),
        }
        r.update(items_of(s))
        r.update(pay_of(s))
        out.append(r)
    return out


NOW = time.time()


def build_items(mt):
    ship = mt.get("shipments") or {}
    items = []
    for tid in sorted(ship.keys()):
        s = ship[tid]
        for it in (s.get("shipment_items") or []):
            items.append({
                "shipment_id": tid,
                "status": s.get("status"),
                "status_group": status_group(s.get("status")),
                "item_id": it.get("item_id"),
                "order_id": it.get("order_id"),
                "item_type": it.get("item_type"),
                "item_description": it.get("item_description"),
                "item_price": it.get("item_price"),
                "delivery_hub": s.get("delivery_hub"),
                "total_price": s.get("total_price"),
            })
    return items


def build_detail(raw):
    """PII detail -> private dataset."""
    res = raw.get("results") or {}
    out = {}
    for tid, v in res.items():
        ci = v.get("customer_info") or {}
        hi = v.get("hub_info") or {}
        bi = v.get("bag_info") or {}
        ecs = v.get("event_current_status")
        if isinstance(ecs, dict):
            e0 = ecs
        elif isinstance(ecs, list):
            e0 = (ecs[0] if ecs else {}) or {}
        else:
            e0 = {}
        at = v.get("attributes") or []
        out[tid] = {
            "shipment_id": tid,
            "customer_name": ci.get("name"),
            "address1": ci.get("address1"),
            "address2": ci.get("address2"),
            "city": ci.get("city"),
            "state": ci.get("state"),
            "pincode": ci.get("pincode"),
            "hub_name": hi.get("hub_name"),
            "hub_display_name": hi.get("hub_display_name"),
            "hub_city": hi.get("city"),
            "hub_address": hi.get("hub_address"),
            "zone": hi.get("zone"),
            "coc_code": hi.get("coc_code"),
            "merchant_id": (v.get("seller_info") or {}).get("merchant_id"),
            "bag_tracking_id": bi.get("tracking_id"),
            "bag_weight": bi.get("bag_weight"),
            "bag_source_hub": bi.get("source_hub_name"),
            "bag_dest_hub": bi.get("destination_hub_name"),
            "bag_current_hub": bi.get("current_hub_name"),
            "event_status": e0.get("status"),
            "event_desc": e0.get("event_desc"),
            "event_location": e0.get("location"),
            "event_display_name": e0.get("location_display_name"),
            "event_time": e0.get("event_date_time"),
            "event_cs_notes": e0.get("cs_notes"),
            "events": v.get("events") or [],
            "attributes": at,
            "number_of_attempts": v.get("number_of_attempts"),
            "number_of_cd_attempts": v.get("number_of_cd_attempts"),
            "number_of_ncd_attempts": v.get("number_of_ncd_attempts"),
            "is_rto_verification_completed": v.get(
                "is_rto_verification_completed"),
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mt", required=True, help="raw multi-track JSON")
    ap.add_argument("--detail", default="", help="raw per-ID detail JSON")
    ap.add_argument("--out", default=os.path.join(ROOT, "data"))
    ap.add_argument("--public", action="store_true",
                    help="public repo mode: PII aur txn ids hata do")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    mt = json.load(open(a.mt, encoding="utf-8"))
    ships = build_shipments(mt)
    items = build_items(mt)

    if a.public:
        for s in ships:
            for f in TXN_FIELDS:
                if s.get(f):
                    s[f] = "***REDACTED***"
        ships = [{k: s.get(k, "") for k in SHIP_FIELDS} for s in ships]

    ship_path = os.path.join(a.out, "shipments.json")
    with open(ship_path, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "count": len(ships), "shipments": ships},
                  f, ensure_ascii=False, separators=(",", ":"))
    items_path = os.path.join(a.out, "items.json")
    with open(items_path, "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "count": len(items), "items": items},
                  f, ensure_ascii=False, separators=(",", ":"))

    # meta
    stc = Counter(s.get("status") or "UNKNOWN" for s in ships)
    grp = Counter(s.get("status_group") for s in ships)
    cod = 0.0
    for s in ships:
        try:
            cod += float(s.get("total_price") or 0)
        except Exception:
            pass
    meta = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(ships),
        "found": sum(1 for s in ships if s.get("status") != "NOT_FOUND"),
        "missing": sum(1 for s in ships if s.get("status") == "NOT_FOUND"),
        "delivered": sum(1 for s in ships if s.get("is_delivered") == "YES"),
        "non_delivered": sum(1 for s in ships
                             if s.get("is_delivered") == "NO"
                             and s.get("status") != "NOT_FOUND"),
        "cod_total": round(cod, 2),
        "unique_bags": len(set(s.get("bag_id") for s in ships
                               if s.get("bag_id"))),
        "items": len(items),
        "status_counts": dict(stc.most_common()),
        "group_counts": dict(grp.most_common()),
        "source": "TMS multi-track (bulk search) via VPN relay tunnel",
        "has_pii_detail": False,
    }
    if a.detail and os.path.exists(a.detail):
        det = build_detail(json.load(open(a.detail, encoding="utf-8")))
        priv = os.path.join(a.out, "private")
        os.makedirs(priv, exist_ok=True)
        with open(os.path.join(priv, "detail_pii.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"generated": meta["generated"], "count": len(det),
                       "detail": det}, f, ensure_ascii=False)
        meta["has_pii_detail"] = len(det)
        print("private PII detail -> %s (%d records)"
              % (os.path.join(priv, "detail_pii.json"), len(det)))

    with open(os.path.join(a.out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)

    print("shipments -> %s (%d)" % (ship_path, len(ships)))
    print("items     -> %s (%d)" % (items_path, len(items)))
    print("meta      -> %s" % os.path.join(a.out, "meta.json"))
    print("public mode: %s | PII records: %d | txn ids redacted: %s"
          % (a.public, meta.get("has_pii_detail", 0), a.public))


if __name__ == "__main__":
    main()
