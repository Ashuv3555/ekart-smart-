"""Bag data -> web app ke liye data/bags.json.

Input : _bags_bulk.json (raw TMS bag multi-track)
Output: data/bags.json  {bags:[...], index:{shipment_id:[bag,...]}}
"""
import json
import os
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8", errors="replace") if hasattr(
    sys.stdout, "reconfigure") else None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(ROOT), "_bags_bulk.json")
OUT = os.path.join(ROOT, "data", "bags.json")

d = json.load(open(SRC, encoding="utf-8"))
bags = d.get("bags") or {}
index = defaultdict(list)
rows = []
for bid in sorted(bags):
    b = bags[bid]
    sids = b.get("shipment_ids") or []
    for s in sids:
        index[s].append(bid)
    rows.append({
        "bag_tracking_id": bid,
        "bag_status": b.get("bag_status"),
        "shipment_count": len(sids),
        "consignment_id": b.get("consignment_id"),
        "source_hub_name": b.get("source_hub_name"),
        "destination_hub_name": b.get("destination_hub_name"),
        "current_hub_name": b.get("current_hub_name"),
        "bag_receive_time": b.get("bag_receive_time"),
        "shipment_ids": sids,
    })

os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    json.dump({"generated": d.get("generated"),
               "count": len(rows),
               "unique_shipments": len(index),
               "bags": rows,
               "index": dict(index)},
              f, ensure_ascii=False, separators=(",", ":"))
print("bags.json -> %d bags, %d unique shipments (%.1f KB)"
      % (len(rows), len(index), os.path.getsize(OUT) / 1024.0))
