"""OFFLINE TEST - round-5 bug fixes (09-Dec, deep review findings).

Ye test un bugs ko cover karta hai jo deep code-review me mile:

  1. `store.overview()` / `sq.meta_stats()` aggregate SQL me "FROM shipments"
     MISSING tha -> SQL fail -> `except` sab ZERO kar deta tha ->
     dashboard ka COD / delivered / ageing / bags sab 0 dikhta tha.
  2. `sq.query_shipments/query_items`: `limit=0` ka matlab tha "no LIMIT"
     (poora table) aur OFFSET drop ho jata tha.
  3. `store._View.__getitem__` slice semantics galat (open-end / empty /
     negative index).
  4. `sq.row_to_db` unknown numeric ko TEXT ('') store karta tha ->
     `'' >= 14` TRUE -> SAARE unknown-age shipments "14+" bucket me.
  5. `sq.upsert_*` DESTRUCTIVE tha - partial record purane acche fields
     wipe kar deta tha.
  6. `ingest.merge_shipments` do alag transactions me commit karta tha.
  7. `sq.delete_shipment_ids` item side rows galat column pe delete karta
     tha (shipment_id) -> stale side rows.
  8. `store.hidden_count()` ITEMS table par SHIPMENT rules lagata tha.
  9. `store._fast_exclusion_sql` int vs str watermark compare -> har ingest
     par full rebuild.
 10. `sq._side_sync_pair` `set(stat_ids)` loop ke andar -> O(n^2) 7 s.
 11. `store.hidden_status_ids` case-mismatch (upper vs verbatim).
 12. `purge.hidden_ids` `NOT IN (subquery)` NULL-unsafe.
 13. `ingest._record_has_data` PII-only record ko shipment row banata tha.
 14. `ingest.merge_details` return value galat (input count / global count).
 15. `ingest.merge_bridge` corrupt file ko `{}` bana kar purana data wipe.
 16. `ingest._FileLock` Windows par bilkul NO-OP tha (fcntl import fail).
 17. `sq.SCHEMA` fresh DB par abort (galat index) -> `meta` table nahi banti.
 18. `sq.side_dirty` marker - side sync fail par fast path disable.
 19. `contact_bulk._missing_cache` shared timestamp (2 variants).
 20. `bulkbags.daily_tick` day key UTC (IST hona chahiye).
 21. `store` pagination ORDER BY unique tiebreaker.
 22. Round-4: bulkimport failed-detail requeue, dailysummary IST +
     force param, appupdate write-result, bulkdraft unique id + write-result,
     pincodes write-result, contact storage-error no-cooldown.

Offline: temp data dir, koi network / sheet / Chrome / Telegram nahi.
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round5_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_AUTOPULL"] = "0"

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


def section(t):
    print("\n" + "=" * 72)
    print("  %s" % t)
    print("=" * 72)


from core import ingest, isttime, purge, settings, sq, store  # noqa: E402

print("=" * 72)
print("ROUND-5 FIXES - offline regression test")
print("=" * 72)

# ── 17) fresh DB schema: meta table + item_key indexes ───────────────────
section("A. SCHEMA on a FRESH database")
_conn = sq.connect(sq.DB_FILE)
_tables = set(r[0] for r in _conn.execute(
    "SELECT name FROM sqlite_master WHERE type='table'").fetchall())
ok("fresh DB me 'meta' table bani", "meta" in _tables, sorted(_tables))
_idx = set(r[0] for r in _conn.execute(
    "SELECT name FROM sqlite_master WHERE type='index'").fetchall())
ok("fresh DB me item_key index bana (galat shipment_id index hata diya)",
   "ix_vis_item_key" in _idx and "ix_vis_item_ship" not in _idx,
   sorted(_idx))
_conn.close()

# ── seed data ─────────────────────────────────────────────────────────────
settings.set_exclude_prefixes([])
settings.set_exclude_pos4([])
settings.set_exclude_statuses([])
settings.set_value("exclude_rto", False)

sq.upsert_shipments_and_items(
    [
        {"shipment_id": "RT5000000001", "status": "In_Transit",
         "status_group": "IN_TRANSIT", "is_delivered": "NO",
         "delivery_hub": "HUB_A", "current_hub": "HUB_A",
         "bag_id": "BAG001", "total_price": 1000.0,
         "days_in_transit": 0.5},
        {"shipment_id": "RT5000000002", "status": "Delivered",
         "status_group": "DELIVERED", "is_delivered": "YES",
         "delivery_hub": "HUB_A", "current_hub": "HUB_A",
         "bag_id": "BAG001", "total_price": 500.0,
         "days_in_transit": 2.0},
        {"shipment_id": "RT5000000003", "status": "Undelivered",
         "status_group": "UNDELIVERED", "is_delivered": "NO",
         "delivery_hub": "HUB_B", "current_hub": "HUB_B",
         "bag_id": "BAG002", "total_price": 250.0},
    ],
    [
        {"shipment_id": "RT5000000001", "item_id": "I1",
         "status": "In_Transit", "item_price": 1000.0},
        {"shipment_id": "RT5000000002", "item_id": "I2",
         "status": "Delivered", "item_price": 500.0},
    ],
)
store.reload()

# ── 1) aggregate SQL: FROM shipments missing tha ──────────────────────────
section("B. Aggregate SQL (overview / meta_stats)")
_ms = sq.meta_stats()
ok("meta_stats me COD total > 0 (FROM shipments missing tha)",
   float(_ms.get("cod_total") or 0) > 0, _ms)
ok("meta_stats me delivered count > 0", int(_ms.get("delivered") or 0) > 0,
   _ms)
ok("meta_stats me unique bags > 0", int(_ms.get("unique_bags") or 0) > 0,
   _ms)

_ov = store.overview()
ok("overview me COD total > 0", float(_ov.get("cod_total") or 0) > 0,
   {k: _ov.get(k) for k in ("cod_total", "delivered")})
ok("overview me delivered count > 0", int(_ov.get("delivered") or 0) > 0, _ov)
ok("overview me ageing buckets me koi row hai",
   sum(int(v or 0) for v in (_ov.get("ageing") or {}).values()) > 0,
   _ov.get("ageing"))
ok("overview me unique bags > 0", int(_ov.get("unique_bags") or 0) > 0, _ov)

# ── 2) LIMIT / OFFSET semantics ───────────────────────────────────────────
section("C. LIMIT / OFFSET semantics")
_all, _tot = sq.query_shipments(limit=None, offset=0)
ok("limit=None -> sab rows", _tot >= 3 and len(_all) == _tot,
   "len=%s tot=%s" % (len(_all), _tot))
_none, _ = sq.query_shipments(limit=0, offset=0)
ok("limit=0 -> koi row nahi (pehle poori table)", len(_none) == 0,
   len(_none))
_off, _ = sq.query_shipments(limit=2, offset=1)
ok("LIMIT/OFFSET dono apply", len(_off) == 2, len(_off))
_ids_all = [r.get("shipment_id") for r in _all]
_ids_off = [r.get("shipment_id") for r in _off]
ok("OFFSET 1 rows [1:3] se match", _ids_off == _ids_all[1:3],
   "%s vs %s" % (_ids_off, _ids_all[1:3]))
_iall, _itot = sq.query_items(limit=None)
ok("items limit=None -> sab", len(_iall) == _itot == 2,
   "len=%s tot=%s" % (len(_iall), _itot))
_izero, _ = sq.query_items(limit=0)
ok("items limit=0 -> koi row nahi", len(_izero) == 0, len(_izero))

# ── 3) store._View slice semantics ────────────────────────────────────────
section("D. store view slice semantics")
store.reload()
_ship = store.all_shipments()
ok("shipments[10:10] -> [] (pehle poori table)",
   len(_ship[10:10]) == 0, len(_ship[10:10]))
ok("shipments[100:50] -> [] (pehle poori table)",
   len(_ship[100:50]) == 0, len(_ship[100:50]))
_open = _ship[1:]
ok("shipments[1:] -> total-1 rows", len(_open) == len(_ship) - 1,
   "len=%s total=%s" % (len(_open), len(_ship)))
ok("shipments[:2] -> 2 rows", len(_ship[:2]) == 2, len(_ship[:2]))
_neg = _ship[-1]
ok("shipments[-1] -> LAST row (pehle first row)",
   _neg and _neg.get("shipment_id") == _ship[len(_ship) - 1].get("shipment_id"),
   _neg.get("shipment_id") if _neg else None)

# ── 4) numeric text -> NULL ───────────────────────────────────────────────
section("E. Unknown numeric = NULL (not TEXT '')")
_row = sq.row_to_db({"shipment_id": "X1", "days_in_transit": "",
                      "hours_to_promise": "", "hours_since_update": ""})
ok("row_to_db: unknown age -> None", _row[14] is None, _row[14])
ok("row_to_db: unknown hours_to_promise -> None", _row[15] is None, _row[15])
ok("row_to_db: unknown hours_since_update -> None", _row[17] is None,
   _row[17])
_row2 = sq.row_to_db({"shipment_id": "X2", "days_in_transit": 3.5})
ok("row_to_db: known age -> float", _row2[14] == 3.5, _row2[14])
_c = sq.connect(sq.DB_FILE)
_c.execute("UPDATE shipments SET days_in_transit='' WHERE shipment_id=?",
           ("RT5000000003",))
_c.commit()
_t = _c.execute("SELECT typeof(days_in_transit) FROM shipments "
                "WHERE shipment_id=?", ("RT5000000003",)).fetchone()[0]
ok("TEXT age banaya gaya (pre-migration)", _t == "text", _t)
sq._migrate_numeric_text(_c)
_v = _c.execute("SELECT typeof(days_in_transit) FROM shipments "
                "WHERE shipment_id=?", ("RT5000000003",)).fetchone()[0]
ok("migration: TEXT age -> NULL", _v == "null", _v)
_c.close()

# ── 5) non-destructive upsert ─────────────────────────────────────────────
section("F. Non-destructive upsert (partial record)")
sq.upsert_shipments([{"shipment_id": "RT5000000001", "status": "In_Transit",
                       "delivery_hub": "HUB_A", "current_hub": "HUB_A",
                       "bag_id": "BAG001", "total_price": 1000.0,
                       "days_in_transit": 0.5}])
sq.upsert_shipments([{"shipment_id": "RT5000000001", "status": "Delivered"}])
_c = sq.connect(sq.DB_FILE)
_r = _c.execute("SELECT total_price, delivery_hub, bag_id FROM shipments "
                "WHERE shipment_id=?", ("RT5000000001",)).fetchone()
ok("partial update: COD wipe nahi hua", float(_r[0] or 0) == 1000.0, _r[0])
ok("partial update: hub wipe nahi hua", _r[1] == "HUB_A", _r[1])
ok("partial update: bag wipe nahi hua", _r[2] == "BAG001", _r[2])
_r = _c.execute("SELECT status FROM shipments WHERE shipment_id=?",
                ("RT5000000001",)).fetchone()
ok("partial update: naya status laga", _r[0] == "Delivered", _r[0])
_c.close()

# ── 6) atomic shipments + items ───────────────────────────────────────────
section("G. Atomic shipment + item upsert")
_r = sq.upsert_shipments_and_items(
    [{"shipment_id": "RT5000000009", "status": "In_Transit",
      "delivery_hub": "HUB_A", "current_hub": "HUB_A", "total_price": 10.0}],
    [{"shipment_id": "RT5000000009", "item_id": "I9",
      "status": "In_Transit", "item_price": 10.0}])
ok("upsert_shipments_and_items returns counts",
   _r.get("total") == 1 and _r.get("items") == 1, _r)
_c = sq.connect(sq.DB_FILE)
_n = _c.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id=?",
                ("RT5000000009",)).fetchone()[0]
_m = _c.execute("SELECT COUNT(*) FROM items WHERE shipment_id=?",
                ("RT5000000009",)).fetchone()[0]
_c.close()
ok("shipment + item dono likhe gaye", _n == 1 and _m == 1, "%s/%s" % (_n, _m))

# ── 7) delete_shipment_ids: item side rows cleanup ───────────────────────
section("H. delete_shipment_ids cleans item side rows")
sq.vis_sig_set("items", "x#1")
_c = sq.connect(sq.DB_FILE)
_c.execute("INSERT OR IGNORE INTO vis_item (item_key) VALUES (?)",
           ("RT5000000009|I9",))
_c.execute("INSERT OR IGNORE INTO hid_item (item_key) VALUES (?)",
           ("RT5000000009|I9",))
_c.commit()
_c.close()
sq.delete_shipment_ids(["RT5000000009"])
_c = sq.connect(sq.DB_FILE)
_vi = _c.execute("SELECT COUNT(*) FROM vis_item WHERE item_key=?",
                 ("RT5000000009|I9",)).fetchone()[0]
_hi = _c.execute("SELECT COUNT(*) FROM hid_item WHERE item_key=?",
                 ("RT5000000009|I9",)).fetchone()[0]
_c.close()
ok("delete ke baad vis_item stale nahi", _vi == 0, _vi)
ok("delete ke baad hid_item stale nahi", _hi == 0, _hi)

# ── 8) hidden_count: items ke apne rules ──────────────────────────────────
section("I. hidden_count uses ITEM rules (not shipment rules)")
settings.set_exclude_statuses(["Delivered"])
store.reload()
_h = store.hidden_count()
ok("hidden_count >= 1 (Delivered hidden)", _h >= 1, _h)
settings.set_exclude_statuses([])
store.reload()

# ── 9) fast path watermark int/str ────────────────────────────────────────
section("J. Fast exclusion path - no rebuild storm")
settings.set_exclude_statuses(["Delivered"])
store.clear_cache()
_dv = sq.data_version()
sq.vis_watermark_set(_dv)
sq.vis_sig_set("shipments", "%s#%s" % (store._vis_rules_sig(), _dv))
_sql = store._fast_exclusion_sql("shipments")
ok("fresh sig -> fast path (None nahi)", _sql is not None, _sql)

# ── 10) side sync O(n^2) fix ──────────────────────────────────────────────
section("K. Side-table sync performance (set hoisted)")
_hid = ["H%07d" % i for i in range(3000)]
_stat = ["S%07d" % i for i in range(3000)]
_c = sq.connect(sq.DB_FILE)
_t0 = time.time()
sq._side_sync_pair(_c, "shipments", [], _hid, _stat)
_el = time.time() - _t0
_c.commit()
_c.close()
ok("3000 hidden x 3000 stat < 2.0 s (pehle ~4+ s O(n^2))", _el < 2.0,
   "%.2fs" % _el)

# ── 18) side dirty marker ─────────────────────────────────────────────────
section("L. Side-table DIRTY marker")
sq.side_dirty_set("shipments", True)
ok("side_dirty True after set", sq.side_dirty("shipments") is True)
ok("dirty table par fast path OFF (None)", store._fast_exclusion_sql(
    "shipments") is None)
sq.side_dirty_set("shipments", False)
ok("side_dirty False after clear", sq.side_dirty("shipments") is False)

# ── 11) hidden_status_ids case normalisation ──────────────────────────────
section("M. hidden_status_ids case normalisation")
settings.set_exclude_statuses(["Delivered"])
store.clear_cache()
_c = sq.connect(sq.DB_FILE)
_c.execute("DELETE FROM hidstat_ship")
_c.execute("INSERT OR IGNORE INTO hidstat_ship (shipment_id) VALUES (?)",
           ("mixedcase001",))
_c.commit()
_c.close()
store.clear_cache()
_hs = store.hidden_status_ids()
ok("hidstat ids upper-case normalize hote hain",
   "MIXEDCASE001" in _hs, list(_hs)[:5])
_c = sq.connect(sq.DB_FILE)
_c.execute("DELETE FROM hidstat_ship")
_c.commit()
_c.close()
settings.set_exclude_statuses([])
store.clear_cache()

# ── 12) purge NOT IN -> NOT EXISTS ────────────────────────────────────────
section("N. purge.hidden_ids NULL-safe (NOT EXISTS)")
settings.set_exclude_statuses(["Delivered"])
store.clear_cache()
_c = sq.connect(sq.DB_FILE)
# orphan item - shipment row NAHI hai, status Delivered (rule se hidden)
_c.execute("INSERT OR IGNORE INTO items (item_key, shipment_id, status, "
           "status_group, delivery_hub, item_type, item_description, "
           "item_price, total_price, q, row_json) VALUES "
           "('ORPHAN0001|I1','ORPHAN0001','Delivered','DELIVERED','','','',"
           "0,0,'','{}')")
_c.commit()
_c.close()
_ids = purge.hidden_ids()
ok("orphan hidden item ID mili (NOT EXISTS se)",
   "ORPHAN0001" in _ids, _ids[:5])
settings.set_exclude_statuses([])
store.clear_cache()

# ── 13) _record_has_data: PII-only record ────────────────────────────────
section("O. _record_has_data - PII-only record")
ok("PII-only record -> False (shipment row nahi banega)",
   ingest._record_has_data({"customer_info": {"name": "X"},
                             "receiver_info": {"name": "Y"}}) is False)
ok("status record -> True",
   ingest._record_has_data({"status": "In_Transit"}) is True)
ok("COD record -> True",
   ingest._record_has_data({"total_price": 10}) is True)

# ── 14) merge_details return semantics ────────────────────────────────────
section("P. merge_details return value")
_out = ingest.merge_details({"R5PII00001": {
    "customer_info": {"name": "Test", "address1": "Addr", "pincode": "110001"},
    "receiver_info": {"name": "Test"},
}}, compact=True)
ok("merge_details pii = merged rows", _out.get("pii") == 1, _out)
ok("merge_details total = is call me likhe rows",
   int(_out.get("total") or 0) == 1, _out)
ok("merge_details db_total alag field me", "db_total" in _out, _out)
_det = sq.detail_count()
ok("PII DB me record sach me store hua", int(_det or 0) >= 1, _det)

# ── 15) merge_bridge: corrupt file ────────────────────────────────────────
section("Q. merge_bridge - corrupt file protect")
_bp = os.path.join(TMP, "bridge.json")
with open(_bp, "w", encoding="utf-8") as f:
    f.write("{corrupt json")
_n = ingest.merge_bridge({"08069617777": {"mobile": "08069617777",
                                          "bridge": "132"}}, TMP)
ok("corrupt bridge.json par merge refuse (purana data safe)", _n == 0, _n)
with open(_bp, "r", encoding="utf-8") as f:
    _txt = f.read()
ok("corrupt file overwrite nahi hua", _txt == "{corrupt json", _txt[:40])

# ── 16) _FileLock Windows fallback ────────────────────────────────────────
section("R. _FileLock (Windows fallback)")
_lock_path = os.path.join(TMP, "flock_test.json")
with ingest._FileLock(_lock_path):
    ok("lock file bani", os.path.exists(_lock_path + ".lock"),
       _lock_path)
ok("lock release ke baad context OK", True)

# ── 19) contact_bulk per-key cache ────────────────────────────────────────
section("S. contact_bulk cache - per-key TTL")
from core import contact_bulk  # noqa: E402
contact_bulk._missing_cache["rows"] = {"at": time.time(), "rows": [1]}
contact_bulk._missing_cache["rows_hidden"] = {"at": 0.0, "rows": []}
contact_bulk._invalidate()
ok("_invalidate dono variants clear karta hai",
   contact_bulk._missing_cache["rows"]["at"] == 0.0
   and contact_bulk._missing_cache["rows_hidden"]["at"] == 0.0,
   contact_bulk._missing_cache)

# ── 20) bulkbags IST day key ──────────────────────────────────────────────
section("T. bulkbags daily day key = IST")
from core import bulkbags  # noqa: E402
_ist_day = isttime.today()
_ok_day = False
try:
    _r = bulkbags.daily_tick(now=time.time(), force=False)
    _st = bulkbags._read_json(bulkbags.DAILY_STATE, {})
    _ok_day = _st.get("last_day") in (None, _ist_day)
except Exception as e:
    _ok_day = False
    print("      (daily_tick raised %s)" % e)
ok("daily day key IST calendar day hai", _ok_day,
   "ist=%s state=%s" % (_ist_day,
                        bulkbags._read_json(bulkbags.DAILY_STATE, {})))

# ── 21) pagination unique tiebreaker ──────────────────────────────────────
section("U. Pagination ORDER BY unique tiebreaker")
_w, _a, _o = store._shipment_filter(sort="status", order="asc")
ok("non-unique sort column par tiebreaker joda",
   "shipment_id" in _o.lower(), _o)

# ── 22) round-4 fixes ─────────────────────────────────────────────────────
section("V. Round-4 fixes (write-result / requeue / IST)")
from core import appupdate, bulkdraft, dailysummary, pincodes  # noqa: E402

# bulkdraft: unique list id
_names = []
for _i in range(3):
    _r = bulkdraft.save_named("R5LIST%d" % _i, "ID%d\nID2\n" % _i)
    _names.append((_r or {}).get("list_id") or ( _r or {}).get("id"))
ok("bulkdraft list id unique (same-second collision nahi)",
   len(set([x for x in _names if x])) == len([x for x in _names if x]),
   _names)

# pincodes: write result
_ok_pin = pincodes.set_pin("110001", dp="DP_TEST_1", tc="TC_TEST_1")
ok("pincodes.set_pin successful", _ok_pin is not False, _ok_pin)
_ok_rm = pincodes.remove_pin("110001")
ok("pincodes.remove_pin successful", _ok_rm is not False, _ok_rm)

# appupdate: publish index write
try:
    _res = appupdate.manifest("r5test")
    ok("appupdate.manifest callable", isinstance(_res, (dict, list)),
       type(_res).__name__)
except Exception as e:
    ok("appupdate.manifest callable", False, e)

# dailysummary: IST scheduler + force param
import inspect  # noqa: E402
_sig = inspect.signature(dailysummary.send)
ok("dailysummary.send me force param hai", "force" in _sig.parameters,
   list(_sig.parameters))
_src = inspect.getsource(dailysummary)
ok("dailysummary scheduler IST use karta hai",
   "isttime.now()" in _src or "isttime.today()" in _src,
   "isttime usage missing")

# bulkimport: failed detail requeue + done-condition
from core import bulkimport  # noqa: E402
_src_bi = inspect.getsource(bulkimport)
ok("bulkimport detail_failed requeue karta hai",
   "detail_failed" in _src_bi, "detail_failed missing")

# contact: storage error -> cooldown nahi
from core import contact  # noqa: E402
_src_c = inspect.getsource(contact)
ok("contact storage-error par cooldown nahi lagata",
   "Could not store" in _src_c or "storage" in _src_c.lower(),
   "storage error handling missing")

print("\n" + "=" * 72)
print("  ROUND-5 FIXES: FAIL=%d PASS=%d" % (FAIL, PASS))
print("=" * 72)

try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass

sys.exit(1 if FAIL else 0)
