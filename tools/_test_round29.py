"""ROUND 29 - ALL_BAG_IDS sheet: A=BAG_ID, B=HUB_NAME, C=HUB_ADDRESS, D=BAG_DATE.

  1) _sheet_rows() -> 4 column per row
  2) hub name priority: current -> source -> destination
  3) hub address detail-table map se (hub_addresses.json cache)
  4) bag date: TMS bag_receive_time -> warna pehla scan-date
  5) _norm_date() formats
  6) _ship_dates() SQL (shipments.bag_id -> MIN(latest_update_time))
  7) UI/status me naya push format ka hint
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r29_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


print("=" * 76)
print("ROUND 29 - ALL_BAG_IDS 4-COLUMN SHEET (hub + address + date)")
print("=" * 76)

from core import allbagids as AB  # noqa: E402
from core import sq  # noqa: E402

# ── setup: SQLite shipments + hub cache + bags.json ───────────────────
os.makedirs(os.path.join(TMP, "data"), exist_ok=True)
conn = sqlite3.connect(sq.DB_FILE)
conn.execute("CREATE TABLE IF NOT EXISTS shipments (shipment_id TEXT "
             "PRIMARY KEY, row_json TEXT, bag_id TEXT, "
             "latest_update_time TEXT)")
conn.execute("INSERT OR REPLACE INTO shipments VALUES (?,?,?,?)",
             ("S1", "{}", "EDELKKL-2153250", "2026-12-05 14:22:31"))
conn.execute("INSERT OR REPLACE INTO shipments VALUES (?,?,?,?)",
             ("S2", "{}", "EDELKKL-2153250", "2026-12-01 10:00:00"))
conn.execute("INSERT OR REPLACE INTO shipments VALUES (?,?,?,?)",
             ("S3", "{}", "EDELKKL-2153250", "2026-12-03 09:00:00"))
conn.execute("INSERT OR REPLACE INTO shipments VALUES (?,?,?,?)",
             ("S4", "{}", "EDELKKL-2153251", "2026-12-08 08:15:00"))
conn.commit()
conn.close()

# bags.json (bag records with hub fields)
data_dir = os.path.join(TMP, "data")
bags = {"bags": [
    {"bag_tracking_id": "EDELKKL-2153250", "bag_status": "TERMINATED",
     "shipment_count": 3, "consignment_id": 365333014,
     "source_hub_name": "MotherHub_STV_BTS",
     "destination_hub_name": "KakrolaHub_DEL",
     "current_hub_name": "KakrolaHub_DEL",
     "bag_receive_time": "2026-11-30 09:33:32.0",
     "shipment_ids": ["S1", "S2", "S3"]},
    {"bag_tracking_id": "EDELKKL-2153251", "bag_status": "IN_TRANSIT",
     "shipment_count": 1,
     "source_hub_name": "Motherhub_BLR_Flex",
     "destination_hub_name": "KakrolaHub_DEL",
     "current_hub_name": "",          # khaali -> source fallback
     "bag_receive_time": None,
     "shipment_ids": ["S4"]},
], "index": {}}
with open(os.path.join(data_dir, "bags.json"), "w", encoding="utf-8") as f:
    json.dump(bags, f)

# hub-address cache (detail table se aane wala data simulate)
hubmap = {
    "KAKROLAHUB_DEL": {"hub": "KakrolaHub_DEL",
                       "address": "Kakrola, New Delhi 110042",
                       "city": "New Delhi"},
    "MOTHERHUB_BLR_FLEX": {"hub": "Motherhub_BLR_Flex",
                           "address": "Flex Lane, Bengaluru",
                           "city": "Bengaluru"},
}
with open(AB.HUB_ADDR_CACHE, "w", encoding="utf-8") as f:
    json.dump(hubmap, f)

# ── 1) _sheet_rows 4 column ───────────────────────────────────────────
print("\n=== 1) _sheet_rows() ===")
rows = AB._sheet_rows(["EDELKKL-2153250", "EDELKKL-2153251", "UNKNOWN-1"])
ok("3 rows bani", len(rows) == 3, len(rows))
ok("har row 4 column", all(len(r) == 4 for r in rows), rows)
r0 = rows[0]
ok("A0 = bag id", r0[0] == "EDELKKL-2153250", r0)
ok("B0 = current hub (KakrolaHub_DEL)", r0[1] == "KakrolaHub_DEL", r0)
ok("C0 = hub address (cache se)",
   r0[2] == "Kakrola, New Delhi 110042", r0)
ok("D0 = TMS bag date (2026-11-30)", r0[3] == "2026-11-30", r0)
r1 = rows[1]
ok("B1 = source hub fallback (current khaali tha)",
   r1[1] == "Motherhub_BLR_Flex", r1)
ok("C1 = address map se", r1[2] == "Flex Lane, Bengaluru", r1)
ok("D1 = fallback scan-date (2026-12-08)", r1[3] == "2026-12-08", r1)
r2 = rows[2]
ok("unknown bag -> A hi bhara, baki khaali",
   r2[0] == "UNKNOWN-1" and r2[1] == "" and r2[2] == "" and r2[3] == "",
   r2)

# ── 2) _bag_hub priority ──────────────────────────────────────────────
print("\n=== 2) _bag_hub priority ===")
ok("current pehle",
   AB._bag_hub({"current_hub_name": "C", "source_hub_name": "S",
                "destination_hub_name": "D"}) == "C")
ok("current khaali -> source",
   AB._bag_hub({"current_hub_name": "", "source_hub_name": "S",
                "destination_hub_name": "D"}) == "S")
ok("sab khaali -> destination",
   AB._bag_hub({"destination_hub_name": "D"}) == "D")
ok("kuch nahi -> empty", AB._bag_hub({}) == "")

# ── 3) _norm_date ─────────────────────────────────────────────────────
print("\n=== 3) _norm_date() ===")
ok("ISO time -> date", AB._norm_date("2026-11-30 09:33:32.0") == "2026-11-30")
ok("date only", AB._norm_date("2026-12-05") == "2026-12-05")
ok("DD/MM/YYYY", AB._norm_date("30/11/2026") == "2026-11-30")
ok("DD-MM-YYYY", AB._norm_date("05-12-2026") == "2026-12-05")
ok("empty", AB._norm_date("") == "" and AB._norm_date(None) == "")

# ── 4) _ship_dates SQL ────────────────────────────────────────────────
print("\n=== 4) _ship_dates() ===")
sd = AB._ship_dates(["EDELKKL-2153250", "EDELKKL-2153251", "NOPE-1"])
ok("bag 2153250 -> MIN date 2026-12-01", sd.get("EDELKKL-2153250")
   == "2026-12-01", sd)
ok("bag 2153251 -> 2026-12-08", sd.get("EDELKKL-2153251") == "2026-12-08", sd)
ok("unknown bag absent", "NOPE-1" not in sd, sd)

# ── 5) _bag_date (TMS pehle) ──────────────────────────────────────────
print("\n=== 5) _bag_date() ===")
ok("TMS bag_receive_time jeet-ta hai",
   AB._bag_date("X", {"bag_receive_time": "2026-11-30 09:33:32.0"},
                {"X": "2026-01-01"}) == "2026-11-30")
ok("TMS khaali -> scan-date",
   AB._bag_date("X", {"bag_receive_time": None},
                {"X": "2026-01-02"}) == "2026-01-02")
ok("dono nahi -> empty", AB._bag_date("X", {}, {}) == "")

# ── 6) headers ────────────────────────────────────────────────────────
print("\n=== 6) headers ===")
ok("HEADER = BAG_ID", AB.HEADER == "BAG_ID")
ok("HEADER_HUB = HUB_NAME", AB.HEADER_HUB == "HUB_NAME")
ok("HEADER_HUB_ADDR = HUB_ADDRESS", AB.HEADER_HUB_ADDR == "HUB_ADDRESS")
ok("HEADER_DATE = BAG_DATE", AB.HEADER_DATE == "BAG_DATE")

# ── 7) push code me 4-column writes (static) ─────────────────────────
print("\n=== 7) static: push/auto/rebuild 4-column ===")
src = open(os.path.join(APP, "core", "allbagids.py"),
           encoding="utf-8", errors="replace").read()
ok("_push me _sheet_rows use hota hai",
   "rows = _sheet_rows(part)" in src)
ok("_auto_append me _sheet_rows use hota hai",
   "rows = _sheet_rows(ids)" in src)
ok("_rebuild_run me _sheet_rows use hota hai",
   'ws.update(\n                    "A%d" % (i + 2), _sheet_rows(part)' in src
   or "_sheet_rows(part)" in src)
ok("purana single-column write gaya ([[x] for x in part] nahi)",
   "[[x] for x in part]" not in src, "still present")
ok("header A1:D1 update hota hai", '"A1:D1"' in src)

print("\n" + "=" * 76)
print("ROUND 29 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
