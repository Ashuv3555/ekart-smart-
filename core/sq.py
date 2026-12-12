"""SQLITE DATA LAYER - shipments / items / customer contact.

⚠️ Ye module KYUN bana:
Pehle sab data JSON files me tha. `data/shipments.json` 68,104 rows ka
80 MB ka file ban gaya - use RAM me load karne me ~400 MB lagta tha.
Hostinger (shared hosting) par app MemoryError pe mar jaati thi aur
dashboard pe "0 shipments" dikhta tha.

Ab:
  * data/ekart.db         public rows (shipments + items) - indexed, low RAM
  * private/ekart_pii.db  customer contact (PII) - web root ke BAHAR

WAL mode + per-thread connection:
  * ek writer (import / merge) aur kai readers (screens) ek saath
  * crash hone par data safe (SQLite transaction atomic hai)

JSON files (shipments.json / items.json) sirf FIRST-TIME migration ke liye
rehte hain - naya data DB me jaata hai.
"""
import json
import os
import sqlite3
import threading
import time

try:
    from core import paths, rules
    from core import isttime
except ImportError:                     # direct module import
    from . import paths, rules  # type: ignore
    from . import isttime  # type: ignore

DATA_DIR = paths.DATA_DIR
PRIVATE_DIR = paths.PRIVATE_DIR

DB_FILE = os.environ.get("EKART_DB_FILE") or os.path.join(DATA_DIR,
                                                            "ekart.db")
PII_FILE = os.environ.get("EKART_PII_DB_FILE") or os.path.join(
    PRIVATE_DIR, "ekart_pii.db")

# ── thread local connections (sqlite connection share nahi hota) ─────────
_local = threading.local()
_write_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS shipments (
  shipment_id TEXT PRIMARY KEY,
  status TEXT DEFAULT '',
  status_group TEXT DEFAULT '',
  delivery_hub TEXT DEFAULT '',
  current_hub TEXT DEFAULT '',
  bag_id TEXT DEFAULT '',
  delivery_pincode TEXT DEFAULT '',
  is_delivered TEXT DEFAULT '',
  promise_met TEXT DEFAULT '',
  tier_type TEXT DEFAULT '',
  shipment_type TEXT DEFAULT '',
  total_price REAL DEFAULT 0,
  latest_update_time TEXT DEFAULT '',
  number_of_attempts REAL DEFAULT 0,
  days_in_transit REAL,
  hours_to_promise REAL,
  items_count INTEGER DEFAULT 0,
  hours_since_update REAL,
  bag_shipments_in_batch INTEGER DEFAULT 0,
  q TEXT DEFAULT '',
  row_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ship_id_nocase ON shipments(shipment_id COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_ship_status ON shipments(status);
CREATE INDEX IF NOT EXISTS ix_ship_group ON shipments(status_group);
CREATE INDEX IF NOT EXISTS ix_ship_hub ON shipments(delivery_hub);
CREATE INDEX IF NOT EXISTS ix_ship_bag ON shipments(bag_id);
CREATE INDEX IF NOT EXISTS ix_ship_deliv ON shipments(is_delivered);
CREATE INDEX IF NOT EXISTS ix_ship_pin ON shipments(delivery_pincode);

CREATE TABLE IF NOT EXISTS items (
  item_key TEXT PRIMARY KEY,
  shipment_id TEXT DEFAULT '',
  item_id TEXT DEFAULT '',
  order_id TEXT DEFAULT '',
  status TEXT DEFAULT '',
  status_group TEXT DEFAULT '',
  delivery_hub TEXT DEFAULT '',
  item_type TEXT DEFAULT '',
  item_description TEXT DEFAULT '',
  item_price REAL DEFAULT 0,
  total_price REAL DEFAULT 0,
  q TEXT DEFAULT '',
  row_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_items_ship ON items(shipment_id);
CREATE INDEX IF NOT EXISTS ix_items_type ON items(item_type);
CREATE INDEX IF NOT EXISTS ix_items_order ON items(order_id);

-- ⚡ VISIBLE-ID side tables (08-Dec web-speed fix).
-- Exclusion rules (prefix / 4th-char / status / RTO) pehle SQL me
-- `UPPER(shipment_id) NOT LIKE ?` jaise NON-INDEXED expressions use
-- karte the -> har count/group-by me 327,780 row ka FULL SCAN
-- (COUNT 0.80s, GROUP BY 1.22s, poora page 9s).
-- Ab chhota "visible IDs" side table banta hai aur query
-- `key IN (SELECT key FROM vis_*)` hoti hai -> INDEX backed
-- (COUNT 0.001s, GROUP BY 0.010s -> 100-800x faster).
CREATE TABLE IF NOT EXISTS vis_ship (shipment_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS vis_item (item_key TEXT PRIMARY KEY);

-- ⚡ (08-Dec) HIDDEN-ID side tables - visible ke EXACT complement.
-- "Delete excluded data" feature inhe use karti hai: hidden IDs ko
-- index-backed tarike se nikalna ho to `shipments NOT IN vis_ship`
-- (poora table scan) nahi, seedha `hid_ship` se padhna hai.
-- Ye bhi ingest ke time INCREMENTALLY maintain hote hain.
CREATE TABLE IF NOT EXISTS hid_ship (shipment_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS hid_item (item_key TEXT PRIMARY KEY);
-- status/RTO-only hidden IDs (bags view ke liye - derived + raw status)
CREATE TABLE IF NOT EXISTS hidstat_ship (shipment_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS hidstat_item (item_key TEXT PRIMARY KEY);

-- ⚠️ (09-Dec) BUG FIX: ye do INDEX statements galat column pe the
--    (`vis_item`/`hid_item` me sirf `item_key` hai, `shipment_id` nahi).
--    `executescript` pehli galti pe ABORT ho jata tha -> aage ka
--    `CREATE TABLE meta` KABHI execute nahi hota tha -> fresh install
--    par meta table hi nahi banti -> data_version / vis_sig /
--    vis_watermark sab dead (0 / "" / False) rehte the.
--    Index ab item_key pe hai (wahi column exist karta hai).
CREATE INDEX IF NOT EXISTS ix_vis_item_key ON vis_item(item_key);
CREATE INDEX IF NOT EXISTS ix_hid_item_key ON hid_item(item_key);

CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT
);
"""

PII_SCHEMA = """
CREATE TABLE IF NOT EXISTS detail (
  shipment_id TEXT PRIMARY KEY,
  has_contact INTEGER DEFAULT 0,
  row_json TEXT NOT NULL
);
"""


# ── connection helpers ───────────────────────────────────────────────────
def connect(path=None, init=True):
    """Thread-local SQLite connection (WAL mode)."""
    path = path or DB_FILE
    key = "conn_" + path
    conn = getattr(_local, key, None)
    if conn is not None:
        try:
            conn.execute("SELECT 1")
            return conn
        except Exception:
            conn = None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except Exception:
        pass
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA temp_store=MEMORY")
    except Exception:
        pass
    setattr(_local, key, conn)
    if init:
        _create_tables(conn, path)
    return conn


def _create_tables(conn, path):
    try:
        conn.executescript(PII_SCHEMA if path == PII_FILE else SCHEMA)
        # purane DB me naya column add karo (ALTER safe - hamesha try/catch)
        if path == PII_FILE:
            try:
                conn.execute("ALTER TABLE detail ADD COLUMN has_contact "
                             "INTEGER DEFAULT 0")
            except Exception:
                pass
        conn.commit()
    except Exception as e:
        # ⚠️ (09-Dec) pehle `except: pass` tha - schema create fail hone
        #    par app chup-chaap chalta rehta tha (tables hi nahi thin).
        #    Ab loud log (init() phir bhi crash nahi karega, par issue
        #    visible hoga).
        try:
            print("[SQ] schema create FAILED for %s: %s: %s"
                  % (path, type(e).__name__, e), flush=True)
        except Exception:
            pass


def init():
    """Schema ready karo (idempotent)."""
    conn = connect(DB_FILE)
    connect(PII_FILE)
    _migrate_numeric_text(conn)
    return True


# ⚠️ (09-Dec) One-time cleanup: purane rows me `days_in_transit` /
#    `hours_to_promise` / `hours_since_update` TEXT ('') the - builder
#    unknown ke liye '' deta tha. Text values SQL comparison me big
#    problem the (`'' >= 14` TRUE -> sab "14+" bucket me). Ab unknown
#    NULL hota hai. Ye purane rows ko NULL me convert karta hai.
def _migrate_numeric_text(conn):
    try:
        for col in ("days_in_transit", "hours_to_promise",
                    "hours_since_update"):
            cur = conn.execute(
                "UPDATE shipments SET %s=NULL WHERE typeof(%s)='text'"
                % (col, col))
            if cur.rowcount:
                print("[SQ] migrated %d TEXT %s value(s) -> NULL"
                      % (cur.rowcount, col), flush=True)
        conn.commit()
    except Exception:
        pass


def db_ready():
    """DB tables exist karti hain? (health check ke liye)"""
    try:
        c = connect(DB_FILE)
        row = c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                        "AND name='shipments'").fetchone()
        return bool(row and row[0])
    except Exception:
        return False


def close_all():
    """Thread ke connections band karo (reload se pehle)."""
    for k, v in list(vars(_local).items()):
        if k.startswith("conn_"):
            try:
                v.close()
            except Exception:
                pass
            setattr(_local, k, None)


# ── status rules (MPHub = Marked RTO) ────────────────────────────────────
# Hub name me "MPHub" (jaise "UttamNagarMPHub_DEL", "MakranaMPHub_MAK")
# ka matlab - wo parcel MARKED RTO ho chuka hai. Ye rule data me hard-code
# nahi - query time par lagta hai, isliye TMS ka asli status bhi bacha rehta
# hai (row["tms_status"]).
MPHUB = "MPHUB"
MARKED_RTO = "Marked RTO"
RTO_GROUP = "RTO"

HUB_FIELDS = ("delivery_hub", "current_hub", "bag_source_hub",
              "first_assigned_hub", "first_recieve_hub", "hub_name")

# SQL expression - derived status (filters + facets + counts ke liye)
# ⚠️ (08-Dec) definitions `core/rules.py` me hain (single source of truth)
#    - wahi se row-level evaluation bhi aata hai, to SQL aur Python
#      kabhi mismatch nahi kar sakte.
STATUS_EXPR = rules.STATUS_SHIP_SQL
GROUP_EXPR = rules.GROUP_SHIP_SQL
# items table me current_hub column nahi hai - sirf delivery_hub
ITEM_STATUS_EXPR = rules.STATUS_ITEM_SQL
ITEM_GROUP_EXPR = rules.GROUP_ITEM_SQL


def is_mphub(row):
    """Ye shipment MPHub par hai? (Marked RTO)"""
    for f in HUB_FIELDS:
        v = str((row or {}).get(f) or "")
        if MPHUB in v.upper():
            return True
    return False


def effective_status(row):
    """Row ka derived status - MPHub wale 'Marked RTO'."""
    row = row or {}
    orig = row.get("status") or ""
    if is_mphub(row):
        return MARKED_RTO, orig
    return orig, orig


def apply_status_rules(row):
    """Row me derived status laga do (tms_status bacha kar)."""
    if not isinstance(row, dict):
        return row
    st, orig = effective_status(row)
    if st != orig:
        row["tms_status"] = orig
        row["status"] = st
        row["status_group"] = RTO_GROUP
    return row


def row_to_db(row):
    """Shipment row -> DB columns (list of values)."""
    q = " ".join(str(row.get(k) or "") for k in (
        "shipment_id", "status", "delivery_hub", "current_hub", "bag_id",
        "item_names", "order_ids", "delivery_pincode", "hub_notes",
        "cs_notes", "on_hold_by_ops_reason")).lower()

    def num(k, d=0.0):
        try:
            return float(row.get(k) or d)
        except Exception:
            return d

    def num_or_null(k):
        """Numeric column - unknown ho to NULL (text '' NAHI).

        ⚠️ (09-Dec) BUG FIX: ye 3 field RAW pass hote the - builder
           unknown ke liye `""` deta hai jo SQLite me TEXT column me
           store hota tha. Phir `IFNULL(days_in_transit,0)` TEXT ko
           NAHI badalta (IFNULL sirf NULL badalta hai) -> `'' >= 14`
           SQLite me TRUE hai -> SAARE unknown-age shipments "14+ days"
           bucket me ginte the (430/430!). Aur `IFNULL(x,0) <= 30`
           filter unhe chhod deta tha.
           Ab unknown = SQL NULL -> IFNULL sahi kaam karta hai.
        """
        v = row.get(k)
        if v is None or v == "":
            return None
        try:
            return float(v)
        except Exception:
            return None

    return (
        str(row.get("shipment_id") or ""),
        str(row.get("status") or ""),
        str(row.get("status_group") or ""),
        str(row.get("delivery_hub") or ""),
        str(row.get("current_hub") or ""),
        str(row.get("bag_id") or ""),
        str(row.get("delivery_pincode") or ""),
        str(row.get("is_delivered") or ""),
        str(row.get("promise_met") or ""),
        str(row.get("tier_type") or ""),
        str(row.get("shipment_type") or ""),
        num("total_price"),
        str(row.get("latest_update_time") or ""),
        num("number_of_attempts"),
        num_or_null("days_in_transit"),
        num_or_null("hours_to_promise"),
        int(num("items_count")),
        num_or_null("hours_since_update"),
        int(num("bag_shipments_in_batch")),
        q,
        json.dumps(row, ensure_ascii=False, separators=(",", ":")),
    )


SHIP_COLS = ("shipment_id, status, status_group, delivery_hub, current_hub, "
             "bag_id, delivery_pincode, is_delivered, promise_met, tier_type, "
             "shipment_type, total_price, latest_update_time, "
             "number_of_attempts, days_in_transit, hours_to_promise, "
             "items_count, hours_since_update, bag_shipments_in_batch, q, "
             "row_json")

ITEM_COLS = ("item_key, shipment_id, item_id, order_id, status, "
             "status_group, delivery_hub, item_type, item_description, "
             "item_price, total_price, q, row_json")


def item_to_db(item):
    key = "%s|%s" % (item.get("shipment_id") or "",
                     str(item.get("item_id") or ""))
    q = " ".join(str(item.get(k) or "") for k in (
        "shipment_id", "item_id", "order_id", "item_type",
        "item_description", "status", "delivery_hub")).lower()

    def num(k):
        try:
            return float(item.get(k) or 0)
        except Exception:
            return 0.0
    return (key, str(item.get("shipment_id") or ""), str(item.get("item_id") or ""),
            str(item.get("order_id") or ""), str(item.get("status") or ""),
            str(item.get("status_group") or ""),
            str(item.get("delivery_hub") or ""),
            str(item.get("item_type") or item.get("item_description") or ""),
            str(item.get("item_description") or ""), num("item_price"),
            num("total_price"), q,
            json.dumps(item, ensure_ascii=False, separators=(",", ":")))


# ── writes ───────────────────────────────────────────────────────────────
def _merge_row(old, new):
    """Partial naye record se purane acche fields MAT kaato.

    ⚠️ (09-Dec) BUG FIX: pehle upsert har column ko `excluded.*` se
       overwrite karta tha. TMS se aaya PARTIAL record (multi-track me
       kabhi-kabhi kuch fields missing hote hain) purane acche values
       WIPE kar deta tha - e.g. COD total 1234.5 -> 0.0, hub -> "",
       status -> "". `merge_detail_records` (PII) sahi "skip empty"
       semantics use karta hai - wahi yahan bhi.

    Naya value SIRF tab overwrite karta hai jab wo non-empty ho
    (None / "" / [] / {} NAHI).
    """
    if not old:
        return dict(new or {})
    out = dict(old)
    for k, v in (new or {}).items():
        if v is None or v == "" or v == [] or v == {}:
            continue
        out[k] = v
    return out


def _existing_ship_rows(conn, ids):
    """{shipment_id: row_json(dict)} - sirf existing rows ke liye."""
    out = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        qs = ",".join("?" for _ in part)
        try:
            for rr in conn.execute(
                    "SELECT shipment_id, row_json FROM shipments WHERE "
                    "shipment_id IN (%s)" % qs, part):
                try:
                    out[rr[0]] = json.loads(rr[1] or "{}")
                except Exception:
                    out[rr[0]] = {}
        except Exception:
            pass
    return out


def _merge_ship_rows(conn, rows):
    """(merged_rows, existing_ids) - non-destructive merge + sanitize."""
    ids = [str(r.get("shipment_id")) for r in rows]
    _old = _existing_ship_rows(conn, ids)
    existing = set(_old.keys())
    merged = []
    for r in rows:
        sid = str(r.get("shipment_id"))
        merged.append(_merge_row(_old.get(sid), r))
    # ⚠️ SECURITY: merge ke baad PII/txn fields dobara hatao -
    #    purana row_json me (purane build se) ye fields aa sakte
    #    hain. `_sanitize_public` ingest me lagta hai, par yahan
    #    merge ke baad zaroor hatao (PII web root me nahi jana chahiye).
    try:
        from core.ingest import _sanitize_public
        _sanitize_public(merged)
    except Exception:
        pass
    return merged, existing


def _ship_upsert_tx(conn, rows):
    """Shipment rows ek connection/transaction me likho (no commit)."""
    ids = [str(r.get("shipment_id")) for r in rows]
    merged, existing = _merge_ship_rows(conn, rows)
    payload = [row_to_db(r) for r in merged]
    conn.executemany(
        "INSERT INTO shipments (%s) VALUES (%s) "
        "ON CONFLICT(shipment_id) DO UPDATE SET "
        "status=excluded.status, status_group=excluded.status_group, "
        "delivery_hub=excluded.delivery_hub, current_hub=excluded.current_hub, "
        "bag_id=excluded.bag_id, delivery_pincode=excluded.delivery_pincode, "
        "is_delivered=excluded.is_delivered, promise_met=excluded.promise_met, "
        "tier_type=excluded.tier_type, shipment_type=excluded.shipment_type, "
        "total_price=excluded.total_price, "
        "latest_update_time=excluded.latest_update_time, "
        "number_of_attempts=excluded.number_of_attempts, "
        "days_in_transit=excluded.days_in_transit, "
        "hours_to_promise=excluded.hours_to_promise, "
        "items_count=excluded.items_count, "
        "hours_since_update=excluded.hours_since_update, "
        "bag_shipments_in_batch=excluded.bag_shipments_in_batch, "
        "q=excluded.q, row_json=excluded.row_json"
        % (SHIP_COLS, ",".join("?" for _ in range(21))), payload)
    # ⚡ visible/hidden side tables INCREMENTALLY update (O(new rows))
    # (merged rows se - status sahi ho)
    vis_sync_shipments(conn, merged)
    new = len([i for i in ids if i not in existing])
    return new, len(ids) - new, len(ids)


def upsert_shipments(rows):
    """rows: list of shipment dicts -> DB. Returns {new, updated}."""
    rows = [r for r in (rows or []) if r.get("shipment_id")]
    if not rows:
        return {"new": 0, "updated": 0}
    conn = connect(DB_FILE)
    with _write_lock:
        new, updated, total = _ship_upsert_tx(conn, rows)
        bump_data_version(conn)
        vis_watermark_set(data_version(conn))
        conn.commit()
    return {"new": new, "updated": updated, "total": total}


def _merge_item_rows(conn, items):
    """Non-destructive merge - sirf INHI item keys ke purane rows padho.

    ⚠️ (09-Dec) PERF: pehle `SELECT item_key, row_json FROM items`
       (POORI table + saara JSON parse) har item-upsert par hota tha -
       78k+ items par har bulk pull me seconds+ lag. Ab sirf
       affected keys padhe jaate hain.
    """
    keys = []
    for it in items:
        keys.append("%s|%s" % (it.get("shipment_id") or "",
                               str(it.get("item_id") or "")))
    _old = {}
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        qs = ",".join("?" for _ in part)
        try:
            for r in conn.execute(
                    "SELECT item_key, row_json FROM items WHERE item_key IN "
                    "(%s)" % qs, part):
                try:
                    _old[r[0]] = json.loads(r[1] or "{}")
                except Exception:
                    _old[r[0]] = {}
        except Exception:
            pass
    merged = []
    for it, _k in zip(items, keys):
        merged.append(_merge_row(_old.get(_k), it))
    return merged


def _item_upsert_tx(conn, items):
    """Item rows ek connection/transaction me likho (no commit)."""
    merged = _merge_item_rows(conn, items)
    payload = [item_to_db(i) for i in merged]
    conn.executemany(
        "INSERT INTO items (%s) VALUES (%s) "
        "ON CONFLICT(item_key) DO UPDATE SET "
        "shipment_id=excluded.shipment_id, status=excluded.status, "
        "status_group=excluded.status_group, "
        "delivery_hub=excluded.delivery_hub, item_type=excluded.item_type, "
        "item_description=excluded.item_description, "
        "item_price=excluded.item_price, total_price=excluded.total_price, "
        "q=excluded.q, row_json=excluded.row_json"
        % (ITEM_COLS, ",".join("?" for _ in range(13))), payload)
    # ⚡ visible/hidden side tables INCREMENTALLY update (O(new rows))
    vis_sync_items(conn, merged)
    return len(merged)


def upsert_items(items):
    """items: list of item dicts -> DB."""
    items = [i for i in (items or []) if i.get("shipment_id")]
    if not items:
        return {"total": 0}
    conn = connect(DB_FILE)
    with _write_lock:
        total = _item_upsert_tx(conn, items)
        bump_data_version(conn)
        vis_watermark_set(data_version(conn))
        conn.commit()
    return {"total": total}


def upsert_shipments_and_items(rows, items):
    """Shipments + items EK HI transaction me (atomic).

    ⚠️ (09-Dec) BUG FIX: pehle `ingest.merge_shipments` do alag
       transactions me likhta tha (shipments commit, phir items
       commit). Beech me crash / kill ho to shipments update ho
       chuke hote par items stale rehte - aur visible/hidden side
       tables bhi half-updated hote. Ab EK commit.
    """
    rows = [r for r in (rows or []) if r.get("shipment_id")]
    items = [i for i in (items or []) if i.get("shipment_id")]
    if not rows and not items:
        return {"new": 0, "updated": 0, "items": 0}
    conn = connect(DB_FILE)
    with _write_lock:
        new = updated = total = 0
        if rows:
            new, updated, total = _ship_upsert_tx(conn, rows)
        itotal = _item_upsert_tx(conn, items) if items else 0
        bump_data_version(conn)
        vis_watermark_set(data_version(conn))
        conn.commit()
    return {"new": new, "updated": updated, "total": total,
            "items": itotal}


def upsert_details(detail_map):
    """Customer contact (PII) -> private DB (replace)."""
    if not detail_map:
        return {"total": 0}
    conn = connect(PII_FILE)
    payload = []
    for sid, rec in detail_map.items():
        rec = rec or {}
        flag = 1 if (rec.get("customer_name") or rec.get("address1")
                     or rec.get("address2") or rec.get("pincode")) else 0
        payload.append((str(sid), flag,
                        json.dumps(rec, ensure_ascii=False,
                                   separators=(",", ":"))))
    with _write_lock:
        conn.executemany(
            "INSERT INTO detail (shipment_id, has_contact, row_json) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(shipment_id) DO UPDATE SET "
            "has_contact=excluded.has_contact, row_json=excluded.row_json",
            payload)
        conn.commit()
    return {"total": len(payload)}


def merge_detail_records(pairs):
    """Customer contact MERGE - purana field kabhi mita nahi.

    pairs: [(shipment_id, record_dict), ...]
    Naya record me sirf filled fields likhte hain; khaali field purana
    value (naam / address / pincode) bacha rehta hai.
    """
    pairs = [(str(s), r or {}) for s, r in (pairs or []) if str(s or "").strip()]
    if not pairs:
        return {"total": 0}
    conn = connect(PII_FILE)
    out = []
    with _write_lock:
        for sid, rec in pairs:
            try:
                row = conn.execute(
                    "SELECT row_json FROM detail WHERE shipment_id=?",
                    (sid,)).fetchone()
                cur = json.loads(row[0]) if row else {}
            except Exception:
                cur = {}
            if not isinstance(cur, dict):
                cur = {}
            for k, v in rec.items():
                if v in (None, "", [], {}):
                    continue
                if k in ("events", "attributes"):
                    cur[k] = v or cur.get(k) or []
                else:
                    cur[k] = v
            cur.setdefault("shipment_id", sid)
            flag = 1 if (cur.get("customer_name") or cur.get("address1")
                         or cur.get("address2") or cur.get("pincode")) else 0
            out.append((sid, flag,
                        json.dumps(cur, ensure_ascii=False,
                                   separators=(",", ":"))))
        conn.executemany(
            "INSERT INTO detail (shipment_id, has_contact, row_json) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(shipment_id) DO UPDATE SET "
            "has_contact=excluded.has_contact, row_json=excluded.row_json",
            out)
        conn.commit()
    return {"total": len(out)}


def detail_ids_with_contact():
    """Set of shipment IDs jinke paas customer contact hai."""
    conn = connect(PII_FILE)
    out = set()
    try:
        for r in conn.execute("SELECT shipment_id FROM detail "
                              "WHERE has_contact=1"):
            out.add(r[0])
    except Exception:
        pass
    return out


def meta_stats():
    """meta.json ke liye counts (SQL se - RAM low)."""
    conn = connect(DB_FILE)
    total = shipment_count()
    stc = status_counts()
    grp = group_counts()
    cod = 0.0
    deliv = 0
    miss = 0
    nd = 0
    bags = 0
    try:
        r = conn.execute(
            "SELECT SUM(IFNULL(total_price,0)), "
            "SUM(CASE WHEN %s='Delivered' OR is_delivered='YES' THEN 1 "
            "ELSE 0 END), "
            "SUM(CASE WHEN %s='NOT_FOUND' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN is_delivered='NO' AND %s<>'NOT_FOUND' THEN 1 "
            "ELSE 0 END), "
            "COUNT(DISTINCT IFNULL(bag_id,'')) "
            "FROM shipments"     # ⚠️ (09-Dec) BUG FIX: "FROM shipments"
            #    MISSING tha! SQL fail hota tha ("no such column:
            #    total_price") aur `except: pass` sab ZERO chhod deta
            #    tha -> meta.json / meta table me COD total, delivered,
            #    non-delivered, unique bags sab 0 likhe jaate the.
            % (STATUS_EXPR, STATUS_EXPR, STATUS_EXPR)).fetchone()
        cod = float(r[0] or 0)
        deliv = int(r[1] or 0)
        miss = int(r[2] or 0)
        nd = int(r[3] or 0)
        bags = int(r[4] or 0)
    except Exception as e:
        # ⚠️ (09-Dec) chup-chaap zero MAT likho - log karo
        try:
            print("[SQ] meta_stats aggregate failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        except Exception:
            pass
    return {
        "total": total,
        "found": max(0, total - miss),
        "missing": miss,
        "delivered": deliv,
        "non_delivered": nd,
        "cod_total": round(cod, 2),
        "unique_bags": bags,
        "status_counts": stc,
        "group_counts": grp,
        "generated": isttime.stamp(),
    }


def set_meta(key, value):
    conn = connect(DB_FILE)
    with _write_lock:
        conn.execute("INSERT INTO meta (k, v) VALUES (?, ?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (str(key), json.dumps(value, ensure_ascii=False)))
        conn.commit()


def get_meta(key, default=None):
    try:
        conn = connect(DB_FILE)
        row = conn.execute("SELECT v FROM meta WHERE k=?", (str(key),)).fetchone()
        if not row:
            return default
        return json.loads(row[0])
    except Exception:
        return default


# ── VISIBLE-ID side tables (08-Dec web-speed fix) ────────────────────────
# Exclusion rules (prefix / 4th-char / status / RTO) ka SQL me
# `UPPER(shipment_id) NOT LIKE ?` jaise non-indexed expressions aate
# the -> 327,780 row ka FULL SCAN har query me (0.8-1.2s per count).
# Fix: chhota "visible IDs" side table bana kar query ko
# `key IN (SELECT key FROM vis_*)` pe shift karna -> index backed.
#
# kind      side table   key column
# shipments vis_ship     shipment_id
# items     vis_item     item_key      (per-ITEM status rule ke liye)
VIS_TABLES = {"shipments": ("vis_ship", "shipment_id"),
              "items": ("vis_item", "item_key")}
# hidden-ID side tables (visible ka exact complement)
HID_TABLES = {"shipments": ("hid_ship", "shipment_id"),
              "items": ("hid_item", "item_key")}
# status/RTO-only hidden tables (bags view ke liye)
HSTAT_TABLES = {"shipments": ("hidstat_ship", "shipment_id"),
                "items": ("hidstat_item", "item_key")}
_VIS_SIG_KEY = {"shipments": "vis_ship_sig", "items": "vis_item_sig"}


def data_version(conn=None):
    """Data-change counter (meta table - instant read, no scan)."""
    conn = conn or connect(DB_FILE)
    try:
        r = conn.execute("SELECT v FROM meta WHERE k='data_ver'").fetchone()
        return int(r[0]) if r and r[0] else 0
    except Exception:
        return 0


def bump_data_version(conn=None):
    """Data badla -> version badhao (visible side table stale ho jayegi)."""
    c = conn or connect(DB_FILE)
    try:
        c.execute("INSERT INTO meta (k, v) VALUES ('data_ver', '1') "
                  "ON CONFLICT(k) DO UPDATE SET v = CAST(CAST(v AS INTEGER) "
                  "+ 1 AS TEXT)")
        return True
    except Exception:
        return False


def vis_sig_get(kind):
    """Side table ka last-built signature (rules + data version)."""
    conn = connect(DB_FILE)
    try:
        r = conn.execute("SELECT v FROM meta WHERE k=?",
                         (_VIS_SIG_KEY[kind],)).fetchone()
        return r[0] if r and r[0] else ""
    except Exception:
        return ""


def vis_sig_set(kind, sig):
    conn = connect(DB_FILE)
    try:
        conn.execute("INSERT INTO meta (k, v) VALUES (?, ?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (_VIS_SIG_KEY[kind], str(sig)))
        conn.commit()
        return True
    except Exception:
        return False


def vis_rebuild(kind, where="", params=()):
    """Visible-ID side table rebuild (rule / data change par).

    Ye ek hi transaction me DELETE + INSERT karta hai - readers ko
    purana (ya naya) consistent snapshot dikhta hai (WAL mode).
    """
    n, _ = vis_rebuild_all(kind, where, params)
    return n


def vis_rebuild_all(kind, where="", params=(), hid_where="", hid_params=(),
                    stat_where="", stat_params=()):
    """VISIBLE + HIDDEN side tables ek hi transaction me rebuild.

    ⚠️ Dono ek saath rebuild hote hain warna beech me 'visible' aur
    'hidden' sets disagree kar sakte hain (aur DELETE galat data
    mita deta hai - 08-Dec ka bada bug).

    Returns (visible_count, hidden_count).
    """
    tbl, key = VIS_TABLES[kind]
    hid_tbl, hid_key = HID_TABLES[kind]
    stat_tbl, stat_key = HSTAT_TABLES[kind]
    conn = connect(DB_FILE)
    with _write_lock:
        conn.execute("CREATE TABLE IF NOT EXISTS %s (%s TEXT PRIMARY KEY)"
                     % (tbl, key))
        conn.execute("CREATE TABLE IF NOT EXISTS %s (%s TEXT PRIMARY KEY)"
                     % (hid_tbl, hid_key))
        conn.execute("CREATE TABLE IF NOT EXISTS %s (%s TEXT PRIMARY KEY)"
                     % (stat_tbl, stat_key))
        conn.execute("DELETE FROM %s" % tbl)
        conn.execute("DELETE FROM %s" % hid_tbl)
        conn.execute("DELETE FROM %s" % stat_tbl)
        if where:
            conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s WHERE %s"
                         % (tbl, key, key, kind, where), list(params))
        else:
            conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s"
                         % (tbl, key, key, kind))
        if hid_where:
            conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s WHERE %s"
                         % (hid_tbl, hid_key, hid_key, kind, hid_where),
                         list(hid_params))
        if stat_where:
            conn.execute("INSERT INTO %s (%s) SELECT %s FROM %s WHERE %s"
                         % (stat_tbl, stat_key, stat_key, kind, stat_where),
                         list(stat_params))
        conn.commit()
    return vis_count(kind), hid_count(kind)


# ── INCREMENTAL side-table maintenance (08-Dec speed fix #2) ────────────
# Pehle har bulk-ingest ke baad side table PURI tarah rebuild hoti thi
# (O(total rows)) -> 3 lakh row par 75 s, aur crores of rows par minutes
# (='/api/meta' 75 s hang). Ab naye rows ka visibility ingest ke time
# hi decide karke side tables me daal diya jata hai -> O(new rows) only.
#
#   vis_ship / vis_item  -> visible IDs   (list queries yahan se filter)
#   hid_ship / hid_item  -> hidden IDs    ("Delete excluded data" yahan se)
#
# Dono tables hamesha ek doosre ka complement rehte hain.
def _chunks(seq, n=500):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _side_fill(conn, tbl, key, ids):
    """IDs ko side table me daalo (INSERT OR IGNORE).

    ⚠️ (09-Dec) pehle error CHHUPATA tha (`except: print`) - side
       tables chup-chaap khali/stale reh jaati thi -> listing galat,
       aur "Delete excluded data" galat set delete kar sakta tha.
       Ab FAILURE RETURN karta hai (caller dirty-flag set karta hai).
    """
    for part in _chunks(ids, 500):
        if not part:
            continue
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO %s (%s) VALUES (?)" % (tbl, key),
                [(x,) for x in part])
        except Exception as e:
            print("[VIS] side fill failed (%s.%s): %s" % (tbl, key, e),
                  flush=True)
            return False
    return True


def _side_drop(conn, tbl, key, ids):
    """IDs ko side table se hatao."""
    for part in _chunks(ids, 500):
        if not part:
            continue
        try:
            qs = ",".join("?" for _ in part)
            conn.execute("DELETE FROM %s WHERE %s IN (%s)" % (tbl, key, qs),
                         part)
        except Exception as e:
            print("[VIS] side drop failed (%s.%s): %s" % (tbl, key, e),
                  flush=True)
            return False
    return True


# ── side-table DIRTY marker (09-Dec) ─────────────────────────────────────
# Agar side table sync kabhi fail ho to wo table "dirty" ho jati hai.
# Dirty table par fast (index-backed) path use NAHI hota - legacy SQL
# (core/rules.py - single source of truth) use hota hai + background
# me rebuild schedule hota hai. Isse listing galat nahi hoti.
_SIDE_DIRTY = "side_dirty"


def side_dirty(kind):
    """Ye side table stale hai? (True = rebuild zaroori)."""
    try:
        conn = connect(DB_FILE)
        r = conn.execute("SELECT v FROM meta WHERE k=?",
                         (_SIDE_DIRTY + ":" + str(kind),)).fetchone()
        return bool(r and r[0] and str(r[0]) not in ("", "0"))
    except Exception:
        return False


def side_dirty_set(kind, val=True):
    """Side table dirty flag set/clear."""
    try:
        conn = connect(DB_FILE)
        conn.execute(
            "INSERT INTO meta (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (_SIDE_DIRTY + ":" + str(kind), "1" if val else "0"))
        conn.commit()
        return True
    except Exception:
        return False


def _side_sync_pair(conn, kind, vis_ids, hid_ids, stat_ids=None):
    """vis_* aur hid_* tables ko ek hi transaction me update karo.

    `stat_ids` -> status/RTO rule se hidden IDs (hidstat_* table).

    ⚠️ (09-Dec) koi bhi chunk fail hua to table ko DIRTY mark karte
       hain (side_dirty_set) - fast path tab tak use nahi hoga.
    """
    tbl, key = VIS_TABLES[kind]
    hid_tbl, hid_key = HID_TABLES[kind]
    stat_tbl, stat_key = HSTAT_TABLES[kind]
    ok = True
    with _write_lock:
        ok = _side_fill(conn, tbl, key, vis_ids) and ok
        ok = (_side_drop(conn, tbl, key, hid_ids) and ok)
        ok = _side_fill(conn, hid_tbl, hid_key, hid_ids) and ok
        ok = (_side_drop(conn, hid_tbl, hid_key, vis_ids) and ok)
        # status/RTO-only table: sirf status rule se hidden IDs
        if stat_ids is not None:
            ok = _side_fill(conn, stat_tbl, stat_key, stat_ids) and ok
            ok = (_side_drop(conn, stat_tbl, stat_key, vis_ids) and ok)
            # ⚠️ (09-Dec) PERF BUG FIX: pehle `set(stat_ids)` LIST
            #    COMPREHENSION ke ANDAR banta tha -> 5000 hidden x 5000
            #    status IDs = 7.0 s sirf is expression me (O(n^2)).
            #    Bulk pull me ingest minute-me minutes le raha tha aur
            #    write lock hold karke baaki sab writers block kar raha
            #    tha. Ab set ek baar ban jata hai.
            _stat_set = set(stat_ids)
            ok = (_side_drop(conn, stat_tbl, stat_key,
                             [i for i in hid_ids if i not in _stat_set])
                  and ok)
        if not ok:
            try:
                side_dirty_set(kind, True)
                print("[VIS] %s side tables DIRTY (rebuild pending)"
                      % kind, flush=True)
            except Exception:
                pass


def vis_sync_shipments(conn, rows):
    """Upsert hone wale shipment rows -> side tables update (O(new rows))."""
    vis = []
    hid = []
    stat = []
    for r in (rows or []):
        sid = str(r.get("shipment_id") or "")
        if not sid:
            continue
        try:
            ok = rules.shipment_visible(r)
        except Exception:
            ok = True          # fail-safe: visible (data dikhega, delete nahi)
        (vis if ok else hid).append(sid)
        try:
            if rules.status_hidden_full(r, item=False):
                stat.append(sid)
        except Exception:
            pass
    if not vis and not hid:
        return 0
    _side_sync_pair(conn, "shipments", vis, hid, stat)
    return len(vis) + len(hid)


def vis_sync_items(conn, items):
    """Upsert hone wale item rows -> side tables update (O(new rows))."""
    vis = []
    hid = []
    stat = []
    for it in (items or []):
        if not it.get("shipment_id"):
            continue
        key = "%s|%s" % (str(it.get("shipment_id") or ""),
                         str(it.get("item_id") or ""))
        try:
            ok = rules.item_visible(it)
        except Exception:
            ok = True          # fail-safe: visible
        (vis if ok else hid).append(key)
        try:
            if rules.status_hidden_full(it, item=True):
                stat.append(key)
        except Exception:
            pass
    if not vis and not hid:
        return 0
    _side_sync_pair(conn, "items", vis, hid, stat)
    return len(vis) + len(hid)


def vis_watermark_get():
    """Side tables kis data-version tak sync hain."""
    conn = connect(DB_FILE)
    try:
        r = conn.execute("SELECT v FROM meta WHERE k='vis_watermark'").fetchone()
        return int(r[0]) if r and r[0] else 0
    except Exception:
        return 0


def vis_watermark_set(ver, conn=None):
    own = conn is None
    conn = conn or connect(DB_FILE)
    try:
        conn.execute("INSERT INTO meta (k, v) VALUES ('vis_watermark', ?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(ver),))
        if own:
            conn.commit()
        return True
    except Exception:
        return False


def hidden_shipment_ids():
    """HIDDEN shipment IDs (side table se - index backed, O(hidden))."""
    conn = connect(DB_FILE)
    try:
        return [r[0] for r in conn.execute(
            "SELECT shipment_id FROM hid_ship WHERE shipment_id != ''")]
    except Exception:
        return []


def hidden_item_shipment_ids():
    """HIDDEN items ke shipment IDs (orphan items bhi - jinke shipment
    row nahi hai)."""
    conn = connect(DB_FILE)
    out = []
    try:
        for r in conn.execute(
                "SELECT DISTINCT shipment_id FROM hid_item "
                "WHERE shipment_id != ''"):
            if r[0]:
                out.append(r[0])
    except Exception:
        pass
    return out


def vis_count(kind):
    """Side table me kitne visible IDs hain."""
    conn = connect(DB_FILE)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM %s"
                                % VIS_TABLES[kind][0]).fetchone()[0])
    except Exception:
        return 0


def hid_count(kind):
    """Side table me kitne HIDDEN IDs hain."""
    conn = connect(DB_FILE)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM %s"
                                % HID_TABLES[kind][0]).fetchone()[0])
    except Exception:
        return 0


# ── deletes ──────────────────────────────────────────────────────────────
def delete_shipment_ids(ids):
    """Ye tracking IDs hata do (shipments + items).

    ⚠️ (08-Dec) visible/hidden side tables bhi saaf karne hain - warna
    stale IDs rehte hain aur "Delete excluded data" galat set delete
    karta hai (08-Dec ka bada bug isi wajah se hua tha).
    """
    ids = [str(i) for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"shipments": 0, "items": 0}
    conn = connect(DB_FILE)
    gone_s = 0
    gone_i = 0
    with _write_lock:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            qs = ",".join("?" for _ in part)
            # ⚠️ (09-Dec) item keys PEHLE collect karo - items table
            #    delete hone ke baad lookup nahi hoga.
            try:
                _ikeys = [r[0] for r in conn.execute(
                    "SELECT item_key FROM items WHERE shipment_id IN (%s)"
                    % qs, part).fetchall()]
            except Exception as e:
                print("[SQ] item key lookup failed: %s" % e, flush=True)
                _ikeys = []
            cur = conn.execute("DELETE FROM shipments WHERE shipment_id IN (%s)"
                               % qs, part)
            gone_s += cur.rowcount or 0
            cur = conn.execute("DELETE FROM items WHERE shipment_id IN (%s)"
                               % qs, part)
            gone_i += cur.rowcount or 0
            # side tables - deleted IDs ka hisaab hatao
            # ⚠️ (09-Dec) BUG FIX: `vis_item`/`hid_item` me
            #    `shipment_id` COLUMN HI NAHI HAI (sirf `item_key`) -
            #    delete hamesha fail hota tha aur `except: pass` se
            #    chup-chaap reh jata tha -> STALE side rows bachte rehte
            #    (08-Dec ke data-loss bug ka exact source).
            for tbl, key in (("vis_ship", "shipment_id"),
                             ("hid_ship", "shipment_id")):
                try:
                    conn.execute("DELETE FROM %s WHERE %s IN (%s)"
                                 % (tbl, key, qs), part)
                except Exception as e:
                    print("[SQ] side delete failed (%s.%s): %s"
                          % (tbl, key, e), flush=True)
            # item side rows - item_key se
            if _ikeys:
                for tbl in ("vis_item", "hid_item"):
                    for part2 in _chunks(_ikeys, 500):
                        _q2 = ",".join("?" for _ in part2)
                        try:
                            conn.execute(
                                "DELETE FROM %s WHERE item_key IN (%s)"
                                % (tbl, _q2), part2)
                        except Exception as e:
                            print("[SQ] item side delete failed (%s): %s"
                                  % (tbl, e), flush=True)
        bump_data_version(conn)
        vis_watermark_set(data_version(conn), conn)
        conn.commit()
    return {"shipments": gone_s, "items": gone_i}


def delete_item_keys(keys):
    """Ye item keys hata do (sirf item rows - shipment row nahi)."""
    keys = [str(k) for k in (keys or []) if str(k or "").strip()]
    if not keys:
        return 0
    conn = connect(DB_FILE)
    gone = 0
    with _write_lock:
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            qs = ",".join("?" for _ in part)
            try:
                cur = conn.execute("DELETE FROM items WHERE item_key IN (%s)"
                                   % qs, part)
                gone += cur.rowcount or 0
            except Exception:
                pass
            for tbl in ("vis_item", "hid_item"):
                try:
                    conn.execute("DELETE FROM %s WHERE item_key IN (%s)"
                                 % (tbl, qs), part)
                except Exception:
                    pass
        bump_data_version(conn)
        vis_watermark_set(data_version(conn), conn)
        conn.commit()
    return gone


def hidden_item_keys():
    """HIDDEN item keys (side table se - index backed)."""
    conn = connect(DB_FILE)
    try:
        return [r[0] for r in conn.execute("SELECT item_key FROM hid_item")]
    except Exception:
        return []


def hidden_status_ids():
    """STATUS / RTO rule se hidden shipment IDs (index-backed).

    ⚡ (08-Dec) pehle ye poore table ka scan karta tha (STATUS_EXPR
    expression) -> crores of rows par minutes. Ab `hidstat_ship` side
    table se padhta hai.
    """
    conn = connect(DB_FILE)
    try:
        return set(r[0] for r in conn.execute(
            "SELECT shipment_id FROM hidstat_ship WHERE shipment_id != ''"))
    except Exception:
        return set()


def delete_detail_ids(ids):
    ids = [str(i) for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return 0
    conn = connect(PII_FILE)
    gone = 0
    with _write_lock:
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            qs = ",".join("?" for _ in part)
            cur = conn.execute("DELETE FROM detail WHERE shipment_id IN (%s)"
                               % qs, part)
            gone += cur.rowcount or 0
        conn.commit()
    return gone


# ── DELETE ALL (one-click wipe - 12-Dec) ────────────────────────────────
def delete_all_shipments():
    """SAARE shipment rows + item rows delete (side tables bhi saaf).

    ⚠️ Ye "delete all shipments" button ke liye hai - poori table ek
       statement me khaali hoti hai (100K+ rows par bhi seconds me).
       Side tables (vis/hid/hidstat) bhi saaf karni zaroori hai - warna
       stale IDs reh jate hain aur "delete excluded data" galat set
       delete karta hai (08-Dec ka data-loss bug isi wajah se tha).
    """
    conn = connect(DB_FILE)
    gone = {"shipments": 0, "items": 0}
    with _write_lock:
        try:
            cur = conn.execute("DELETE FROM shipments")
            gone["shipments"] = cur.rowcount or 0
            cur = conn.execute("DELETE FROM items")
            gone["items"] = cur.rowcount or 0
        except Exception as e:
            print("[SQ] delete_all_shipments failed: %s" % e, flush=True)
            return gone
        for tbl in ("vis_ship", "hid_ship", "hidstat_ship"):
            try:
                conn.execute("DELETE FROM %s" % tbl)
            except Exception as e:
                print("[SQ] side delete failed (%s): %s" % (tbl, e),
                      flush=True)
        for tbl in ("vis_item", "hid_item", "hidstat_item"):
            try:
                conn.execute("DELETE FROM %s" % tbl)
            except Exception as e:
                print("[SQ] side delete failed (%s): %s" % (tbl, e),
                      flush=True)
        try:
            bump_data_version(conn)
            vis_watermark_set(data_version(conn), conn)
        except Exception:
            pass
        conn.commit()
    return gone


def delete_all_details():
    """SAARE customer-detail (PII) rows delete."""
    conn = connect(PII_FILE)
    gone = 0
    with _write_lock:
        try:
            cur = conn.execute("DELETE FROM detail")
            gone = cur.rowcount or 0
            conn.commit()
        except Exception as e:
            print("[SQ] delete_all_details failed: %s" % e, flush=True)
    return gone


# ── reads ────────────────────────────────────────────────────────────────
def _rows_from(conn, sql, params=()):
    out = []
    for r in conn.execute(sql, params):
        try:
            row = json.loads(r["row_json"])
        except Exception:
            continue
        out.append(apply_status_rules(row))
    return out


def shipment_count(where="", params=()):
    conn = connect(DB_FILE)
    sql = "SELECT COUNT(*) FROM shipments"
    if where:
        sql += " WHERE " + where
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    except Exception:
        return 0


def item_count(where="", params=()):
    conn = connect(DB_FILE)
    sql = "SELECT COUNT(*) FROM items"
    if where:
        sql += " WHERE " + where
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    except Exception:
        return 0


def item_shipment_count(where="", params=()):
    """Visible shipments jinke paas kam se kam ek item row hai.

    Ek shipment me multiple line items ho sakte hain. Dashboard ka
    shipment-wise "Items" counter unhe double-count NAHI karta; isliye
    COUNT(DISTINCT shipment_id) use hota hai.
    """
    conn = connect(DB_FILE)
    sql = "SELECT COUNT(DISTINCT shipment_id) FROM items"
    if where:
        sql += " WHERE " + where
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    except Exception:
        return 0


def detail_count():
    conn = connect(PII_FILE)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM detail").fetchone()[0])
    except Exception:
        return 0


# ⚠️ (10-Dec round-13) ITEM NAME - shipments table me item ka naam
#    nahi hai (items table me hai). Ye expression dono ko join karta hai
#    -> ORDER BY item name + page rows me item_names fill.
ITEM_NAMES_SQL = (
    "(SELECT GROUP_CONCAT(x.nm, ' | ') FROM ("
    "SELECT DISTINCT COALESCE(NULLIF(i.item_description,''), i.item_type) AS nm "
    "FROM items i WHERE i.shipment_id = shipments.shipment_id "
    "AND COALESCE(NULLIF(i.item_description,''), i.item_type) <> ''"
    ") x)"
)


def item_names_map(shipment_ids):
    """{sid: "item1 | item2"} - batch (1-2 query per 400 IDs)."""
    ids = []
    seen = set()
    for x in (shipment_ids or []):
        s = str(x or "").strip()
        if s and s not in seen:
            seen.add(s)
            ids.append(s)
    if not ids:
        return {}
    out = {}
    conn = connect(DB_FILE)
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        qs = ",".join("?" for _ in part)
        try:
            # ⚠️ SQLite me `SELECT a, DISTINCT b` SYNTAX ERROR hai -
            #    DISTINCT hamesha pehle column ke aage hota hai.
            for r in conn.execute(
                    "SELECT shipment_id, GROUP_CONCAT(nm, ' | ') FROM ("
                    "SELECT DISTINCT shipment_id, COALESCE("
                    "NULLIF(item_description,''), item_type) AS nm "
                    "FROM items WHERE shipment_id IN (%s) "
                    "AND COALESCE(NULLIF(item_description,''), item_type) <> ''"
                    ") GROUP BY shipment_id" % qs, part):
                out[str(r[0] or "")] = str(r[1] or "")
        except Exception:
            continue
    return out


def query_shipments(where="", params=(), order="shipment_id ASC",
                    limit=50, offset=0):
    """(rows, total).

    ⚠️ (09-Dec) BUG FIX: pehle `if limit:` tha -> limit=0 ka matlab tha
       "LIMIT clause hi mat lagao" (poora table!) aur OFFSET bhi drop
       ho jata tha. Ab:
         limit = None -> unlimited (LIMIT -1)
         limit = 0    -> koi row nahi
         offset alag apply hota hai
    """
    conn = connect(DB_FILE)
    total = shipment_count(where, params)
    sql = "SELECT row_json FROM shipments"
    if where:
        sql += " WHERE " + where
    sql += " ORDER BY " + (order or "shipment_id ASC")
    params = list(params)
    if limit is None:
        sql += " LIMIT -1"
    else:
        sql += " LIMIT ?"
        # ⚠️ (12-Dec round-27) DEFENSIVE: limit/offset kabhi bhi raw int
        #    se parse na ho (non-numeric -> ValueError -> HTTP 500).
        try:
            _lim = max(0, int(limit))
        except Exception:
            _lim = 0
        params.append(_lim)
    if offset:
        sql += " OFFSET ?"
        try:
            _off = max(0, int(offset))
        except Exception:
            _off = 0
        params.append(_off)
    try:
        cur = conn.execute(sql, params)
    except Exception:
        return [], total
    out = []
    for r in cur:
        try:
            out.append(apply_status_rules(json.loads(r[0])))
        except Exception:
            continue
    return out, total


def iter_shipments(where="", params=(), order=""):
    """Streaming iterator (RAM me sab rows nahi aate)."""
    conn = connect(DB_FILE)
    sql = "SELECT row_json FROM shipments"
    if where:
        sql += " WHERE " + where
    if order:
        sql += " ORDER BY " + order
    try:
        cur = conn.execute(sql, list(params))
    except Exception:
        return
    for r in cur:
        try:
            yield apply_status_rules(json.loads(r[0]))
        except Exception:
            continue


def iter_items(where="", params=(), order=""):
    conn = connect(DB_FILE)
    sql = "SELECT row_json FROM items"
    if where:
        sql += " WHERE " + where
    if order:
        sql += " ORDER BY " + order
    try:
        cur = conn.execute(sql, list(params))
    except Exception:
        return
    for r in cur:
        try:
            yield apply_status_rules(json.loads(r[0]))
        except Exception:
            continue


def query_items(where="", params=(), order="item_key ASC", limit=50, offset=0):
    """(rows, total) - item rows, sirf ek page (RAM low).

    ⚠️ (09-Dec) BUG FIX: `if limit:` -> limit=0 ka matlab tha "no LIMIT"
       (poora table) aur OFFSET drop. Ab limit=None -> unlimited,
       limit=0 -> koi row nahi, offset alag apply hota hai.
       Default order bhi `rowid` se `item_key` par badla (rowid
       insertion-order ka artefact hai - delete+re-insert se pagination
       unstable ho jati thi).
    """
    conn = connect(DB_FILE)
    total = item_count(where, params)
    sql = "SELECT row_json FROM items"
    if where:
        sql += " WHERE " + where
    sql += " ORDER BY " + (order or "item_key ASC")
    args = list(params)
    if limit is None:
        sql += " LIMIT -1"
    else:
        sql += " LIMIT ?"
        args.append(max(0, int(limit)))
    if offset:
        sql += " OFFSET ?"
        args.append(max(0, int(offset)))
    try:
        cur = conn.execute(sql, args)
    except Exception:
        return [], total
    out = []
    for r in cur:
        try:
            out.append(apply_status_rules(json.loads(r[0])))
        except Exception:
            continue
    return out, total


def item_facets_sql(where="", params=()):
    """Item-level distinct values (status / hub / type / order)."""
    conn = connect(DB_FILE)
    out = {}
    specs = (("status", ITEM_STATUS_EXPR), ("group", ITEM_GROUP_EXPR),
             ("hub", "delivery_hub"), ("type", "item_type"),
             ("order", "order_id"))
    for name, expr in specs:
        rows = []
        sql = "SELECT %s AS v, COUNT(*) AS n FROM items" % expr
        if where:
            sql += " WHERE " + where
        sql += " GROUP BY v"
        try:
            for r in conn.execute(sql, list(params)):
                v = r["v"]
                if v in (None, ""):
                    continue
                rows.append((v, int(r["n"])))
        except Exception:
            rows = []
        rows.sort(key=lambda kv: (-kv[1], str(kv[0])))
        out[name] = rows
    return out


def hub_counts(where="", params=()):
    """{delivery_hub: count} - SQL se (RAM low)."""
    conn = connect(DB_FILE)
    out = {}
    sql = "SELECT delivery_hub, COUNT(*) FROM shipments"
    if where:
        sql += " WHERE " + where
    sql += " GROUP BY delivery_hub"
    try:
        for r in conn.execute(sql, list(params)):
            if r[0]:
                out[r[0]] = int(r[1])
    except Exception:
        pass
    return out


def shipment_ids(where="", params=()):
    """Sirf tracking IDs (RAM-light)."""
    conn = connect(DB_FILE)
    sql = "SELECT shipment_id FROM shipments"
    if where:
        sql += " WHERE " + where
    try:
        for r in conn.execute(sql, list(params)):
            yield r[0]
    except Exception:
        return


def item_shipment_ids():
    """Item rows ke shipment IDs (unique nahi - list)."""
    conn = connect(DB_FILE)
    try:
        for r in conn.execute("SELECT shipment_id FROM items"):
            yield r[0]
    except Exception:
        return


def shipment_ids_in(ids):
    """Ye tracking IDs jo `shipments` table me hain (index-backed).

    ⚡ (08-Dec) pehle `for sid in sq.shipment_ids() if sid in want` -
    poora table scan + Python set lookup. Crores of rows par bahut slow.
    Ab chunked `IN` query -> primary key index use hota hai.
    """
    ids = [str(i) for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return []
    out = []
    conn = connect(DB_FILE)
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        qs = ",".join("?" for _ in part)
        try:
            for r in conn.execute(
                    "SELECT shipment_id FROM shipments WHERE shipment_id IN "
                    "(%s)" % qs, part):
                out.append(r[0])
        except Exception:
            continue
    return out


def shipment_ids_in_ci(ids):
    """Case-insensitive variant of :func:`shipment_ids_in`.

    The normal path stays indexed/exact.  Only IDs not found there get a
    small ``UPPER(...)`` fallback, so a mixed-case tracking ID cannot make
    an existing shipment row look absent in Bags Creator / Bulk Bags.
    """
    raw = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    if not raw:
        return []
    exact = shipment_ids_in(raw)
    found = {str(x).strip().upper() for x in exact}
    missing = [x for x in raw if x.upper() not in found]
    if not missing:
        return exact
    out = list(exact)
    seen = {str(x).strip().upper() for x in out}
    conn = connect(DB_FILE)
    for i in range(0, len(missing), 400):
        part = missing[i:i + 400]
        qs = ",".join("?" for _ in part)
        try:
            # A NOCASE index is kept on shipment_id, so this remains
            # index-backed even for a large ledger (no UPPER() full scan).
            for r in conn.execute(
                    "SELECT shipment_id FROM shipments WHERE shipment_id "
                    "COLLATE NOCASE IN (%s)" % qs, part):
                actual = r[0]
                key = str(actual).strip().upper()
                if key not in seen:
                    out.append(actual)
                    seen.add(key)
        except Exception:
            continue
    return out


def detail_ids():
    """PII detail ke shipment IDs."""
    conn = connect(PII_FILE)
    try:
        for r in conn.execute("SELECT shipment_id FROM detail"):
            yield r[0]
    except Exception:
        return


def get_shipment(sid):
    conn = connect(DB_FILE)
    try:
        # Tracking IDs are case-insensitive in practice.  The NOCASE index
        # keeps this lookup index-backed while avoiding a false "missing"
        # result when the request spelling differs from the stored row.
        r = conn.execute(
                "SELECT row_json FROM shipments WHERE shipment_id=? "
                "COLLATE NOCASE", (str(sid),)).fetchone()
    except Exception:
        return None
    if not r:
        return None
    try:
        return apply_status_rules(json.loads(r[0]))
    except Exception:
        return None


def get_detail(sid):
    conn = connect(PII_FILE)
    try:
        r = conn.execute("SELECT row_json FROM detail WHERE shipment_id=?",
                         (str(sid),)).fetchone()
    except Exception:
        return None
    if not r:
        return None
    try:
        return json.loads(r[0])
    except Exception:
        return None


def get_items_for_shipment(sid):
    """Us shipment ke item rows (list of dict)."""
    conn = connect(DB_FILE)
    out = []
    try:
        for r in conn.execute(
                "SELECT row_json FROM items WHERE shipment_id=? "
                "ORDER BY item_key", (str(sid),)):
            try:
                out.append(json.loads(r[0]))
            except Exception:
                continue
    except Exception:
        return out
    return out


def fill_from_items(row, sid):
    """Shipment row ke KHAALI fields items table se bhar do.

    ⚠️ CASE (07-Dec): TMS multi-track ne ek ID ke liye empty record
       return kiya (`status: null, delivery_hub: null, ...`). Usse
       merge ne ek KHALI shipments row bana diya - aur items table ka
       asli data (status / hub / COD / item) us row ke peeche chhup
       gaya. Ab khali fields items se fill ho jaate hain.
    """
    its = get_items_for_shipment(sid)
    if not its:
        return row
    st = its[0].get("status") or ""
    grp = its[0].get("status_group") or ""
    hub = ""
    total = 0.0
    names = []
    orders = []
    for it in its:
        if not hub:
            hub = it.get("delivery_hub") or ""
        try:
            total += float(it.get("total_price") or 0)
        except Exception:
            pass
        nm = it.get("item_description") or it.get("item_type") or ""
        if nm and nm not in names:
            names.append(str(nm))
        oid = str(it.get("order_id") or "")
        if oid and oid not in orders:
            orders.append(oid)
    row = dict(row or {})
    if not row.get("shipment_id"):
        row["shipment_id"] = str(sid or "")
    if not row.get("status") and st:
        row["status"] = st
    if not row.get("status_group") and grp:
        row["status_group"] = grp
    if not row.get("delivery_hub") and hub:
        row["delivery_hub"] = hub
    if not row.get("total_price") and total:
        row["total_price"] = round(total, 2)
    if not row.get("item_names") and names:
        row["item_names"] = " | ".join(names)
    if not row.get("order_ids") and orders:
        row["order_ids"] = ", ".join(orders)
    if not row.get("items_count"):
        row["items_count"] = len(its)
    if not row.get("is_delivered"):
        row["is_delivered"] = ("YES" if str(row.get("status") or "").lower()
                               in ("delivered", "delivery_update") else "NO")
    row["_from_items"] = True
    return apply_status_rules(row)


def shipment_from_items(sid):
    """Shipment row NAHI hai par item rows hain -> pseudo shipment row.

    ⚠️ ROOT CAUSE (07-Dec): legacy `data/items.json` ka shipment-ID set
       `data/shipments.json` se BADA tha (105,988 vs 68,104). SQLite
       migration ne dono alag-alag import kiye -> 37,217 orphan
       shipment-IDs jinme items hain par shipments row nahi. Un IDs ka
       data UI me "missing" dikhta tha.

       Ab un IDs ke liye item rows se ek minimal shipment row banaya
       jaata hai (status / hub / COD / item names / order ids). Isse:
         * Shipments view me ID dikhti hai
         * Labels / DP popup me order aata hai
       `_from_items=True` flag lagta hai - caller ko pata rehta hai ki
       ye row item data se bani hai (PII detail alag se aati hai).
    """
    sid = str(sid or "").strip()
    if not sid:
        return None
    if not get_items_for_shipment(sid):
        return None
    return fill_from_items({}, sid)


def orphan_shipment_ids(limit=0):
    """Item rows jinke liye shipments row NAHI hai (list of IDs).

    Ye "missing" IDs hain - inme items data hai par shipment record
    nahi (legacy items.json ⊃ shipments.json artifact).
    """
    conn = connect(DB_FILE)
    sql = ("SELECT DISTINCT i.shipment_id FROM items i "
           "LEFT JOIN shipments s ON s.shipment_id = i.shipment_id "
           "WHERE s.shipment_id IS NULL AND i.shipment_id != ''")
    if limit:
        sql += " LIMIT %d" % int(limit)
    out = []
    try:
        for r in conn.execute(sql):
            out.append(r[0])
    except Exception:
        return out
    return out


def facets_sql(where="", params=()):
    """status / group / hub / tier / type / bag counts (derived status)."""
    conn = connect(DB_FILE)
    out = {}
    specs = (("status", STATUS_EXPR), ("group", GROUP_EXPR),
             ("hub", "delivery_hub"), ("tier", "tier_type"),
             ("type", "shipment_type"), ("bag", "bag_id"))
    for name, expr in specs:
        rows = []
        sql = ("SELECT %s AS v, COUNT(*) AS n FROM shipments" % expr)
        if where:
            sql += " WHERE " + where
        sql += " GROUP BY v"
        try:
            for r in conn.execute(sql, list(params)):
                v = r["v"]
                if v in (None, ""):
                    continue
                rows.append((v, int(r["n"])))
        except Exception:
            rows = []
        rows.sort(key=lambda kv: (-kv[1], str(kv[0])))
        out[name] = rows
    return out


def status_counts(where="", params=()):
    """{status: count} - derived status ke saath."""
    conn = connect(DB_FILE)
    out = {}
    sql = "SELECT %s AS v, COUNT(*) AS n FROM shipments" % STATUS_EXPR
    if where:
        sql += " WHERE " + where
    sql += " GROUP BY v"
    try:
        for r in conn.execute(sql, list(params)):
            out[r["v"] or "UNKNOWN"] = int(r["n"])
    except Exception:
        pass
    return out


def group_counts(where="", params=()):
    conn = connect(DB_FILE)
    out = {}
    sql = "SELECT %s AS v, COUNT(*) AS n FROM shipments" % GROUP_EXPR
    if where:
        sql += " WHERE " + where
    sql += " GROUP BY v"
    try:
        for r in conn.execute(sql, list(params)):
            out[r["v"] or "UNKNOWN"] = int(r["n"])
    except Exception:
        pass
    return out


# ── first-time migration (JSON -> SQLite) ────────────────────────────────
def migrate_from_json(data_dir=None, log=print):
    """Pehli baar: JSON files -> SQLite. Returns counts."""
    data_dir = data_dir or DATA_DIR
    sp = os.path.join(data_dir, "shipments.json")
    ip = os.path.join(data_dir, "items.json")
    res = {"shipments": 0, "items": 0}
    if shipment_count() > 0:
        return res
    if not os.path.exists(sp):
        return res
    try:
        with open(sp, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception as e:
        log("[DB] shipments.json read failed: %s" % e)
        return res
    rows = doc.get("shipments") or []
    if not rows:
        return res
    log("[DB] migrating %d shipments into SQLite…" % len(rows))
    res = upsert_shipments(rows)
    if os.path.exists(ip):
        try:
            with open(ip, encoding="utf-8") as f:
                idoc = json.load(f)
            its = idoc.get("items") or []
            if its:
                log("[DB] migrating %d items into SQLite…" % len(its))
                upsert_items(its)
                res["items"] = len(its)
        except Exception as e:
            log("[DB] items.json read failed: %s" % e)
    return res


def pii_migrate_from_json(log=print):
    """PII detail JSON -> private DB (first time)."""
    if detail_count() > 0:
        return 0
    p = os.path.join(PRIVATE_DIR, "detail_pii.json")
    if not os.path.exists(p):
        return 0
    try:
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception as e:
        log("[DB] detail_pii.json read failed: %s" % e)
        return 0
    det = (doc or {}).get("detail") or {}
    if not det:
        return 0
    log("[DB] migrating %d customer details into SQLite…" % len(det))
    try:
        merge_detail_records([(sid, rec) for sid, rec in det.items()])
    except Exception as e:
        log("[DB] detail migration failed: %s" % e)
        return 0
    return len(det)


def rebuild_contact_flags():
    """has_contact flag dobara banao (purane rows ke liye)."""
    conn = connect(PII_FILE)
    n = 0
    try:
        rows = conn.execute("SELECT shipment_id, row_json FROM detail "
                            "WHERE has_contact=0").fetchall()
    except Exception:
        return 0
    upd = []
    for r in rows:
        try:
            d = json.loads(r[1])
        except Exception:
            d = {}
        flag = 1 if (d.get("customer_name") or d.get("address1")
                     or d.get("address2") or d.get("pincode")) else 0
        if flag:
            upd.append((flag, r[0]))
    if upd:
        with _write_lock:
            conn.executemany("UPDATE detail SET has_contact=? "
                             "WHERE shipment_id=?", upd)
            conn.commit()
    n = len(upd)
    return n


def db_stats():
    """Health / status screen ke liye."""
    return {
        "db_file": DB_FILE,
        "pii_file": PII_FILE,
        "shipments": shipment_count(),
        "items": item_count(),
        "details": detail_count(),
        "db_mb": round(os.path.getsize(DB_FILE) / 1048576.0, 2)
        if os.path.exists(DB_FILE) else 0,
        "checked": isttime.stamp(),
    }
