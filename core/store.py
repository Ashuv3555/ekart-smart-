"""DATA STORE - shipments/items/detail load, filter, sort, paginate.

⚠️ SQLite backend (core/sq.py):
Pehle sab data JSON files me tha (shipments.json 80 MB) - use RAM me load
karne me ~400 MB lagta tha aur Hostinger par app MemoryError pe "0
shipments" dikha deti thi. Ab data SQLite DB me hai:
  * data/ekart.db         shipments + items (indexed)
  * private/ekart_pii.db  customer contact (PII, web root ke bahar)

Is file ka public API SAME hai (load / all_shipments / items / get /
detail / query / facets / overview ...) - bas data RAM me nahi rehta.

Exclusion rules (dashboard wide):
  * tracking-ID prefix list      (jaise "FMPP")
  * 4th-character rule           (jaise "P" -> FMPP..., MYEP...)
  * STATUS rule list             (admin status-wise exclude karta hai)
  * RTO rule                     (Marked RTO / RTO shipments hide)
"""
import json
import os
import threading
import time

try:                                    # package import
    from core import match as matcher
    from core import paths
    from core import phrasematch
    from core import rules
    from core import settings as settings_mod
    from core import sq
except ImportError:                     # direct module import
    from . import match as matcher  # type: ignore
    from . import paths  # type: ignore
    from . import phrasematch  # type: ignore
    from . import rules  # type: ignore
    from . import settings as settings_mod  # type: ignore
    from . import sq  # type: ignore

DATA_DIR = paths.DATA_DIR

# ⚠️ (08-Dec) RLock (re-entrant) zaroori hai: background threads
# (bag-summary / exclusion-breakdown / warm-up) ke andar `load()` /
# `bag_dataset()` call hote hain jo dobara `_lock` le lete hain.
# Plain Lock me -> self-deadlock -> poora app hang (08-Dec incident).
_lock = threading.RLock()
_state = {"shipments": None, "items": None, "meta": {}, "detail": None,
          "bags": [], "bag_index": {}, "loaded_at": None, "by_id": None}
_migrated = {"shipments": False, "pii": False}


def _read(name, default=None):
    p = os.path.join(DATA_DIR, name)
    if not os.path.exists(p):
        return default
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


# ── lazy views (RAM me poori list nahi) ──────────────────────────────────
def _legacy_exclusion_sql(table="shipments"):
    """LEGACY exclusion rules -> (SQL, params).

    ⚠️ Ye query NON-INDEXED expressions use karti hai
       (`UPPER(shipment_id) NOT LIKE ?`, `SUBSTR(...)`) -> 3 lakh+ row ka
       FULL SCAN. Sirf side-table BANANE ke liye use hoti hai - normal
       queries `_exclusion_sql()` (fast path) use karti hain.

    Definition `core/rules.py` me hai (single source of truth) - wahi
    row-level evaluation bhi deta hai, to SQL aur Python kabhi mismatch
    nahi kar sakte.
    """
    return rules.legacy_where(table)


# ⚡ (08-Dec) WEB-SPEED FIX - index-backed exclusion filtering.
# Problem : `_legacy_exclusion_sql` ka `UPPER(shipment_id) NOT LIKE ?`
#           index use nahi kar sakta -> har COUNT / GROUP BY / page query
#           me 327,780 row ka full scan (COUNT 0.80s, GROUP BY 1.22s,
#           poora shipments page ~9s, app CPU 88%, waitress queue 27+).
# Fix     : chhota "visible IDs" side table (vis_ship / vis_item) banao
#           aur query ko `key IN (SELECT key FROM vis_*)` pe shift karo
#           -> INDEX backed (COUNT 0.001s, GROUP BY 0.010s).
# Safety  : side table na ban paye to legacy SQL pe automatic fallback
#           (results same rehte hain - sirf speed slow).
_VIS_LOCK = threading.RLock()
_VIS_MIN_GAP = 15.0        # do rebuild ke beech kam se kam gap (seconds)
# side-table format version - isme change = signature badlegi = rebuild.
# (08-Dec) v2: hid_ship / hid_item / hidstat_* tables add hui.
# (09-Dec) v3: status rule ab DERIVED + RAW dono check karta hai
#              (rebuild path aur ingest path ab EXACTLY same).
_VIS_FORMAT = "v3"
_VIS_STATE = {"shipments": {"at": 0.0, "sig": ""},
              "items": {"at": 0.0, "sig": ""}}
_VIS_BG = {"running": False, "at": 0.0, "table": "", "error": ""}


def _vis_rules_sig():
    """Exclusion rules ka signature (data version se alag).

    ⚠️ DB path bhi shaamil hai - test / multi-DB scenarios me same rules
       par do alag DB ho sakte hain (side table per-DB hoti hai).
    """
    return "%s|%s|%s" % (sq.DB_FILE, _VIS_FORMAT, rules.sig())


def _vis_rebuild(table, rules_sig, dver):
    """Visible + HIDDEN side tables rebuild (thread-safe - ek thread kare).

    ⚠️ (08-Dec) dono tables EK HI transaction me rebuild hoti hain -
    warna beech me 'visible' aur 'hidden' sets disagree kar sakte hain
    aur DELETE galat data mita deta hai.
    """
    with _VIS_LOCK:
        full = "%s#%s" % (rules_sig, dver)
        st = _VIS_STATE[table]
        if st["sig"] == full:
            return True                   # already fresh (in-process)
        where, params = rules.legacy_where(table)
        hid_where, hid_params = rules.hidden_where(table)
        stat_where, stat_params = rules.status_hidden_where(table)
        t0 = time.time()
        try:
            nv, nh = sq.vis_rebuild_all(table, where, params,
                                        hid_where, hid_params,
                                        stat_where, stat_params)
            # ⚠️ (09-Dec) BUG FIX: pehle `vis_sig_set` ka result IGNORE
            #    hota tha aur `st["sig"] = full` HAMESHA set hota tha -
            #    storage error par process ko "fresh" samajh aata tha jabki
            #    sig disk par likha hi nahi gaya (har request par stale
            #    detect -> baar-baar full rebuild).
            #    Ab: write fail par sig update nahi hota.
            if not sq.vis_sig_set(table, full):
                print("[VIS] %s sig save FAILED - next request par dubara "
                      "rebuild hoga" % table, flush=True)
                st["sig"] = ""
                return False
            sq.vis_watermark_set(dver)
            # rebuild successful -> dirty flag clear
            try:
                sq.side_dirty_set(table, False)
            except Exception:
                pass
            st["sig"] = full
            st["at"] = time.time()
            print("[VIS] %s rebuilt: visible=%d hidden=%d (%.2fs)"
                  % (table, nv, nh, time.time() - t0), flush=True)
            return True
        except Exception as e:
            print("[VIS] %s rebuild failed (%s) - legacy SQL pe fallback"
                  % (table, e), flush=True)
            st["sig"] = ""
            return False


def _vis_background_rebuild(table, rules_sig, dver):
    """Side table stale hai -> BACKGROUND me rebuild (request block nahi).

    ⚠️ (08-Dec) pehle ye request ke andar hota tha -> '/api/meta' 75 s
    hang karta tha. Ab background thread me chalta hai - user ko turant
    response milta hai.
    """
    with _VIS_LOCK:
        if _VIS_BG["running"]:
            return False
        _VIS_BG["running"] = True
        _VIS_BG["at"] = time.time()
        _VIS_BG["table"] = table
        _VIS_BG["error"] = ""

    def run():
        try:
            _vis_rebuild(table, rules_sig, dver)
        except Exception as e:
            _VIS_BG["error"] = "%s: %s" % (type(e).__name__, e)
        finally:
            with _VIS_LOCK:
                _VIS_BG["running"] = False

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return True
    except Exception:
        with _VIS_LOCK:
            _VIS_BG["running"] = False
        return False


def _fast_exclusion_sql(table="shipments"):
    """Index-backed exclusion SQL (side table) - ya None (fallback)."""
    if table not in ("shipments", "items"):
        return None
    if not has_exclusion():
        return None                       # koi rule nahi -> koi filter nahi
    rules_sig = _vis_rules_sig()
    dver = str(sq.data_version())
    stored = sq.vis_sig_get(table) or ""
    s_rules, _, s_ver = stored.partition("#")
    # ⚠️ (09-Dec) side table DIRTY ho to fast path use NAHI hoga -
    #    (side sync kabhi fail hua -> table stale hai). Tab tak
    #    legacy SQL (core/rules.py - single source of truth) use hoga
    #    + background rebuild.
    try:
        if sq.side_dirty(table):
            if sq.vis_count(table) > 0:
                _vis_background_rebuild(table, rules_sig, dver)
            elif not _vis_rebuild(table, rules_sig, dver):
                pass
            return None
    except Exception:
        pass
    if s_rules != rules_sig:
        # RULE badla -> side table STALE hai.
        # ⚠️ (08-Dec) #4: rebuild O(N) hai -> crores of rows par minute.
        # Isliye rebuild BACKGROUND me chalu karte hain, par IS request
        # ke liye LEGACY SQL use karte hain (correctness > speed).
        # Legacy SQL hamesha sahi result deta hai (core/rules.py ka
        # single source of truth) - rebuild complete hone ke baad
        # fast (index-backed) path apne aap lag jata hai.
        if sq.vis_count(table) > 0:
            _vis_background_rebuild(table, rules_sig, dver)
            return None
        # table khaali hai (first time) -> inline rebuild (warna kuch
        # dikhega hi nahi)
        if not _vis_rebuild(table, rules_sig, dver):
            return None
    elif s_ver != dver and int(sq.vis_watermark_get() or 0) != int(dver or 0):
        # ⚠️ (09-Dec) BUG FIX: `vis_watermark_get()` INT return karta hai
        #    aur `dver` STR hai -> `57 != "57"` HAMESHA True -> har ingest
        #    par full O(N) background rebuild schedule hota tha (75 s hang
        #    ki wajah) aur request legacy full-scan SQL par chala jata
        #    tha. Ab dono int me compare hote hain.
        # ⚡ (08-Dec) DATA badla - par ab side tables INCREMENTALLY
        # maintain hoti hain (sq.vis_sync_*), to har ingest par O(N)
        # rebuild NAHI hota (yehi 75 s hang ki wajah tha).
        # Rebuild sirf tab chahiye jab kisi bahri writer ne raw SQL se
        # likha ho (watermark mismatch).
        if sq.vis_count(table) == 0:
            # table khaali hai par data hai -> self-heal (inline)
            if not _vis_rebuild(table, rules_sig, dver):
                return None
        else:
            # background me rebuild + is request ke liye legacy SQL
            # (stale side table se WRONG data dikhna nahi chahiye)
            _vis_background_rebuild(table, rules_sig, dver)
            return None
    tbl, key = sq.VIS_TABLES[table]
    return "%s IN (SELECT %s FROM %s)" % (key, key, tbl), []


def _exclusion_sql(table="shipments"):
    """Active exclusion rules -> (SQL, params).

    Ye har list view (shipments, items, leads, reports, app API) me lagti
    hai - sirf ek jagah nahi.

    table = "shipments" | "items"
    """
    fast = _fast_exclusion_sql(table)
    if fast is not None:
        return fast
    return _legacy_exclusion_sql(table)


def _orphan_item_sql():
    """ORPHAN items filter - jinke shipment VISIBLE nahi hai.

    ⚠️ (09-Dec) USER BUG: items list me 2,625 items dikh rahe the jabki
       sirf 683 items ke shipment VISIBLE the (649 shipments). 2,536
       items ORPHAN the:
         * 1,121 -> unke shipment HIDDEN the (Exclusion rules)
         * 2,247 -> unka shipment row hi nahi hai (stale/garbage rows)
       Isi liye "items 3,297 vs shipments 703" mismatch dikhta tha.

       ⚠️ Ye filter LISTING ke liye hai - Exclusions menu ka hidden-count
          (hidden_item_count) sirf RULES se hide hone wale items ginta
          hai (orphan alag - delete nahi hote).
    """
    fast = _fast_exclusion_sql("shipments")
    if fast is not None:
        return fast[0], list(fast[1])
    w, p = _legacy_exclusion_sql("shipments")
    if not w:
        return "", []
    return ("shipment_id IN (SELECT shipment_id FROM shipments WHERE %s)"
            % w), list(p)


def _items_listing_sql():
    """Items LISTING ka SQL (exclusion rules + orphan filter)."""
    w, p = _exclusion_sql("items")
    ow, op = _orphan_item_sql()
    if not ow:
        return w, list(p)
    if w:
        return ("(%s) AND (%s)" % (w, ow)), list(p) + list(op)
    return ow, list(op)


class _View:
    """Lazy list-like view - list() chahiye to list(view) karo."""

    def __init__(self, kind):
        self.kind = kind

    # -- helpers --
    def _where(self):
        # ⚠️ (09-Dec) items listing me ORPHAN items (hidden/missing
        #    shipment) filter hote hain - warna items list me garbage
        #    rows dikhte the (2,536 orphan vs 683 real).
        if self.kind == "items":
            return _items_listing_sql()
        return _exclusion_sql(self.kind)

    def __iter__(self):
        w, p = self._where()
        if self.kind == "shipments":
            return sq.iter_shipments(w, p)
        return sq.iter_items(w, p)

    def __len__(self):
        w, p = self._where()
        if self.kind == "shipments":
            return sq.shipment_count(w, p)
        return sq.item_count(w, p)

    def __bool__(self):
        try:
            return len(self) > 0
        except Exception:
            return False

    def __getitem__(self, i):
        w, p = self._where()
        if isinstance(i, slice):
            start = i.start or 0
            stop = i.stop if i.stop is not None else None
            # ⚠️ (09-Dec) BUG FIX: pehle `limit=None` jaata tha jab stop
            #    None tha -> sq.py me "no LIMIT" -> POORI table return
            #    hoti thi (`shipments[10:]` = 994 rows, chahiye tha 984).
            #    Aur `shipments[10:10]` -> limit=0 -> bhi poori table.
            #    Ab:
            #      stop None -> limit=None (SQLite LIMIT -1 = unlimited
            #                   + OFFSET apply hota hai)
            #      stop <= start -> [] (koi row nahi)
            if stop is None:
                limit = None
            else:
                limit = max(0, int(stop) - int(start))
                if limit == 0:
                    return []
            if self.kind == "shipments":
                rows, _ = sq.query_shipments(w, p, "shipment_id ASC",
                                             limit=limit, offset=start)
                return rows
            rows, _ = sq.query_items(w, p, "item_key ASC", limit=limit,
                                     offset=start)
            return rows
        # ⚠️ negative index pehle offset=-1 hota tha -> SQLite usko 0
        #    samajhta tha -> PEHLA row return hota tha (last nahi).
        try:
            idx = int(i)
        except Exception:
            raise TypeError("index must be an integer or slice")
        if idx < 0:
            total = len(self)
            idx = max(0, total + idx)
        if self.kind == "shipments":
            rows, _ = sq.query_shipments(w, p, "shipment_id ASC", limit=1,
                                         offset=idx)
            return rows[0] if rows else None
        rows, _ = sq.query_items(w, p, "item_key ASC", limit=1, offset=idx)
        return rows[0] if rows else None


class _DetailView:
    """Lazy mapping - customer contact (PII) SQLite se."""

    def get(self, sid, default=None):
        d = sq.get_detail(sid)
        return d if d is not None else default

    def __getitem__(self, sid):
        d = sq.get_detail(sid)
        if d is None:
            raise KeyError(sid)
        return d

    def __contains__(self, sid):
        return sq.get_detail(sid) is not None

    def __len__(self):
        return sq.detail_count()

    def __iter__(self):
        return iter(self.keys())

    def keys(self):
        conn = sq.connect(sq.PII_FILE)
        try:
            for r in conn.execute("SELECT shipment_id FROM detail"):
                yield r[0]
        except Exception:
            return

    def items(self):
        for k in self.keys():
            yield k, sq.get_detail(k)

    def values(self):
        for k in self.keys():
            yield sq.get_detail(k)

    def get_map(self):
        """Poora map (rarely needed - RAM heavy)."""
        out = {}
        conn = sq.connect(sq.PII_FILE)
        try:
            for r in conn.execute("SELECT shipment_id, row_json FROM detail"):
                try:
                    out[r[0]] = json.loads(r[1])
                except Exception:
                    continue
        except Exception:
            pass
        return out


class _ByIdView:
    """shipment_id -> row (lazy, SQLite se)."""

    def get(self, sid, default=None):
        row = sq.get_shipment(sid)
        return row if row is not None else default

    def __getitem__(self, sid):
        row = sq.get_shipment(sid)
        if row is None:
            raise KeyError(sid)
        return row

    def __contains__(self, sid):
        return sq.get_shipment(sid) is not None

    def __len__(self):
        return sq.shipment_count()

    def keys(self):
        conn = sq.connect(sq.DB_FILE)
        try:
            for r in conn.execute("SELECT shipment_id FROM shipments"):
                yield r[0]
        except Exception:
            return

    def items(self):
        for k in self.keys():
            yield k, sq.get_shipment(k)

    def values(self):
        for k in self.keys():
            yield sq.get_shipment(k)


# ── load / reload ────────────────────────────────────────────────────────
def _migrate_subprocess(log=None):
    """Bade JSON ko app process me NAHI, alag process me migrate karo.

    80 MB ka shipments.json app process me parse karne se ~500 MB RAM chahiye
    - app uss waqt MemoryError pe mar jaati thi ("0 shipments"). Isliye
    migration ek chhote subprocess me hoti hai; uske baad app sirf SQLite
    DB kholti hai (RAM me data nahi).
    """
    script = os.path.join(paths.APP_ROOT, "tools", "migrate_to_sqlite.py")
    if not os.path.exists(script):
        sq.migrate_from_json(DATA_DIR)
        sq.pii_migrate_from_json()
        return False
    env = dict(os.environ)
    env["EKART_DATA_DIR"] = DATA_DIR
    env["EKART_PRIVATE_DIR"] = paths.PRIVATE_DIR
    try:
        import subprocess
        import sys as _sys
        subprocess.run([_sys.executable, script], env=env, timeout=2400,
                       stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except Exception:
        try:
            sq.migrate_from_json(DATA_DIR)
            sq.pii_migrate_from_json()
        except Exception:
            return False
    return True


def _ensure_migrated():
    """First time: JSON files -> SQLite (agar abhi tak nahi hua)."""
    if not _migrated["shipments"]:
        try:
            if sq.shipment_count() == 0 and os.path.exists(
                    os.path.join(DATA_DIR, "shipments.json")):
                _migrate_subprocess()
            _migrated["shipments"] = True
        except Exception:
            pass
    if not _migrated["pii"]:
        try:
            if sq.detail_count() == 0 and os.path.exists(
                    os.path.join(paths.PRIVATE_DIR, "detail_pii.json")):
                _migrate_subprocess()
            _migrated["pii"] = True
        except Exception:
            pass


def load(force=False):
    """(Re)load data - heavy rows SQLite se aate hain (RAM me nahi)."""
    with _lock:
        _ensure_migrated()
        if force or not _state["bags"]:
            bg = _read("bags.json", {}) or {}
            _state["bags"] = bg.get("bags") or []
            _state["bag_index"] = bg.get("index") or {}
        if force or not _state["meta"]:
            _state["meta"] = _read("meta.json", {}) or {}
        if _state["shipments"] is None:
            _state["shipments"] = _View("shipments")
        if _state["items"] is None:
            _state["items"] = _View("items")
        if _state["detail"] is None:
            _state["detail"] = _DetailView()
        if _state["by_id"] is None:
            _state["by_id"] = _ByIdView()
        _state["loaded_at"] = time.time()
        return _state


def reload():
    clear_cache()
    return load(force=True)


def meta():
    st = load()
    return st["meta"]


# ── TRACKING-ID / STATUS EXCLUSION ───────────────────────────────────────
def excluded_prefixes():
    """Active excluded tracking-ID prefixes (upper-case)."""
    return settings_mod.exclude_prefixes()


def excluded_pos4():
    """4th position par jo characters hide karne hain (e.g. ['P'])."""
    return settings_mod.exclude_pos4()


def excluded_statuses():
    """Status-wise exclusion list (admin settings)."""
    return settings_mod.exclude_statuses()


def exclude_rto():
    """RTO / Marked RTO shipments hidden? (default ON)"""
    return settings_mod.exclude_rto()


def exclusion_rules():
    """(prefixes, pos4-chars) - active exclusion rules."""
    return settings_mod.exclude_prefixes(), settings_mod.exclude_pos4()


def has_exclusion():
    """True agar koi exclusion rule active hai."""
    prefixes, pos4 = exclusion_rules()
    return bool(prefixes or pos4 or excluded_statuses() or exclude_rto())


def _match_id(shipment_id, prefixes, pos4):
    """Tracking ID match: prefix rule ya 4th-character rule."""
    sid = str(shipment_id or "").strip().upper()
    if not sid:
        return False
    for p in (prefixes or []):
        if p and sid.startswith(p):
            return True
    for ch in (pos4 or []):
        if ch and len(sid) >= 4 and sid[3] == ch:
            return True
    return False


def is_excluded(shipment_id, prefixes=None, pos4=None):
    """True agar tracking ID excluded rule se match hota hai."""
    if prefixes is None and pos4 is None:
        prefixes, pos4 = exclusion_rules()
    elif prefixes is None:
        prefixes = settings_mod.exclude_prefixes()
    elif pos4 is None:
        pos4 = settings_mod.exclude_pos4()
    return _match_id(shipment_id, prefixes, pos4)


def is_shipment_excluded(shipment_id):
    """Full shipment exclusion check (ID + STATUS/RTO rules).

    ``is_excluded()`` sirf tracking-ID prefix / 4th-character rules cover
    karta hai. Assignment aur app queues ke liye STATUS/RTO exclusion bhi
    matter karta hai, isliye un paths me ye helper use hota hai.

    ⚠️ Status/RTO verdict side-table se nahi, CURRENT shipment row se
       nikala jaata hai. Side table rebuild ke dauran stale ho sakti hai
       (ya rules change hone par purani ho sakti hai) - assignment path me
       stale verdict se hidden shipment assign ho jaati thi. Row-level
       ``core.rules.shipment_visible()`` single source of truth hai.
    """
    sid = str(shipment_id or "").strip()
    if not sid:
        return True
    if is_excluded(sid):
        return True

    # No status/RTO rule: ID rules decide the result.
    if not (excluded_statuses() or exclude_rto()):
        return False

    # Read the authoritative shipment row.  A missing row is not an
    # exclusion (IDs can be queued before their shipment has arrived),
    # but a database/read failure must fail closed for assignment paths.
    try:
        conn = sq.connect(sq.DB_FILE)
        row = conn.execute(
            "SELECT row_json FROM shipments WHERE shipment_id=? COLLATE NOCASE",
            (sid,)).fetchone()
        if not row:
            return False
        rec = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
        if not isinstance(rec, dict):
            return True
        rec.setdefault("shipment_id", sid)
        return not rules.shipment_visible(rec)
    except Exception:
        # Fail closed: an unknown exclusion result must never allow an
        # assignment to slip through.
        return True


def exclude_hidden(rows, key="shipment_id"):
    """Rows list se excluded tracking IDs hata do."""
    prefixes, pos4 = exclusion_rules()
    if not prefixes and not pos4:
        return list(rows)
    return [r for r in rows
            if not _match_id(r.get(key), prefixes, pos4)]


def filter_ids(ids):
    """Plain ID list se ID-prefix exclusions hata do (legacy helper)."""
    prefixes, pos4 = exclusion_rules()
    if not prefixes and not pos4:
        return list(ids)
    return [i for i in ids if not _match_id(i, prefixes, pos4)]


def filter_visible_ids(ids):
    """Remove every excluded shipment from an ID list.

    This is the full policy (tracking-ID prefix / 4th-character rules plus
    status and RTO rules).  Bag-derived queues must use this helper before
    they ask TMS for shipment details.  Order and spelling are preserved;
    duplicates are removed case-insensitively.
    """
    out = []
    seen = set()
    for raw in (ids or []):
        sid = str(raw or "").strip()
        if not sid:
            continue
        key = sid.upper()
        if key in seen:
            continue
        seen.add(key)
        if is_shipment_excluded(sid):
            continue
        out.append(sid)
    return out


def split_visible_ids(ids):
    """(visible_ids, excluded_ids) using the full exclusion policy."""
    visible = []
    hidden = []
    seen = set()
    for raw in (ids or []):
        sid = str(raw or "").strip()
        if not sid:
            continue
        key = sid.upper()
        if key in seen:
            continue
        seen.add(key)
        if is_shipment_excluded(sid):
            hidden.append(sid)
        else:
            visible.append(sid)
    return visible, hidden


def all_shipments():
    """Shipments WITHOUT the excluded tracking-ID prefixes (lazy view)."""
    load()
    return _state["shipments"]


def items():
    """Items WITHOUT the excluded shipments (lazy view)."""
    load()
    return _state["items"]


def get(shipment_id):
    """Raw shipment record (excluded IDs bhi - internal flow ke liye)."""
    load()
    return sq.get_shipment(shipment_id)


def get_full(shipment_id):
    """Shipment record - missing/empty fields items se bhar do.

    ⚠️ Legacy `items.json` ka ID set `shipments.json` se bada tha ->
       37,217 orphan IDs (items hain, shipments row nahi). Un IDs ko
       "missing" dikhane se labels / DP popup me order gayab hota tha.

    ⚠️ Doosra case: TMS multi-track ne kabhi-kabhi EMPTY record return
       kiya (status/hub/COD sab null) -> merge ne khali shipments row
       bana di aur items ka data chhup gaya. Ab `fill_from_items()`
       un fields ko items se bhar deta hai.
    """
    load()
    row = sq.get_shipment(shipment_id)
    if row and (row.get("status") or row.get("status_group")
                or row.get("delivery_hub")):
        # asli row hai - bas khali fields items se fill karo
        return sq.fill_from_items(row, shipment_id)
    pseudo = sq.shipment_from_items(shipment_id)
    if pseudo:
        return pseudo
    return row or {}


def detail(shipment_id):
    load()
    return sq.get_detail(shipment_id)


def has_detail():
    load()
    return sq.detail_count() > 0


def hidden_shipment_count():
    """Shipment store me se kitne tracking IDs exclude hue hain."""
    w, p = _exclusion_sql("shipments")
    total = sq.shipment_count()
    vis = sq.shipment_count(w, p) if w else total
    return max(0, total - vis)


def hidden_count():
    """Kitne known tracking IDs exclude hue hain (shipments + bags dono)."""
    load()
    hidden_ship = hidden_shipment_count()
    hidden_items = 0
    # ⚠️ (09-Dec) BUG FIX: pehle yahan SHIPMENT rules (current_hub,
    #    delivery_hub, status...) ITEMS table pe apply hote the ->
    #    SQL error ("no such column: current_hub") -> item_count 0
    #    return karta -> hidden_items = total_items (994!) - yeh
    #    "hidden item rows" number bilkul GALAT tha.
    #    Ab items ke apne rules use hote hain.
    w, p = _exclusion_sql("items")
    if w:
        total_items = sq.item_count()
        vis_items = sq.item_count(w, p)
        hidden_items = max(0, total_items - vis_items)
    return hidden_ship + hidden_items


def status_hidden_counts():
    """Kitne shipments status rule se hide hue (UI ke liye)."""
    load()
    w, p = _exclusion_sql("shipments")
    total = sq.shipment_count()
    vis = sq.shipment_count(w, p) if w else total
    return {"total": total, "visible": vis, "hidden": max(0, total - vis)}


# ── filtering / sorting / pagination ────────────────────────────────────
def _num(v):
    try:
        return float(v)
    except Exception:
        return None


def _shipment_filter(q=None, status=None, group=None, hub=None, tier=None,
                     stype=None, delivered=None, promise=None, bag=None,
                     attempts=None, days=None, from_date=None, to_date=None,
                     sort="shipment_id", order="asc", show_hidden=False):
    """Shipment filters -> (where_sql, params, order_sql).

    `show_hidden=True` -> exclusion rules (prefix / 4th-char / status / RTO)
    IGNORE hoti hain - admin ko hidden data dekhna ho tab.
    """
    status = status or []
    group = group or []
    hub = hub or []
    tier = tier or []
    stype = stype or []
    bag = bag or []
    if isinstance(status, str):
        status = [status]
    if isinstance(group, str):
        group = [group]
    if isinstance(hub, str):
        hub = [hub]
    if isinstance(tier, str):
        tier = [tier]
    if isinstance(stype, str):
        stype = [stype]
    if isinstance(bag, str):
        bag = [bag]

    where, params = ("", []) if show_hidden else _exclusion_sql("shipments")
    parts = [where] if where else []
    args = list(params)

    def in_clause(expr, values):
        marks = ",".join("?" for _ in values)
        parts.append("%s IN (%s)" % (expr, marks))
        args.extend(values)

    if group:
        in_clause(sq.GROUP_EXPR, group)
    if status:
        in_clause(sq.STATUS_EXPR, status)
    if hub:
        in_clause("delivery_hub", hub)
    if tier:
        in_clause("tier_type", tier)
    if stype:
        in_clause("shipment_type", stype)
    if bag:
        in_clause("bag_id", bag)
    if delivered in ("YES", "NO"):
        parts.append("is_delivered = ?")
        args.append(delivered)
    if promise:
        parts.append("promise_met = ?")
        args.append(promise)
    if attempts:
        try:
            parts.append("IFNULL(number_of_attempts,0) >= ?")
            args.append(int(attempts))
        except Exception:
            pass
    if days:
        try:
            parts.append("IFNULL(days_in_transit,0) <= ?")
            args.append(float(days))
        except Exception:
            pass
    if from_date:
        parts.append("IFNULL(latest_update_time,'') >= ?")
        args.append(from_date)
    if to_date:
        parts.append("IFNULL(latest_update_time,'') <= ?")
        args.append(to_date + " 23:59:59")
    if q:
        parts.append("q LIKE ?")
        args.append("%" + str(q).strip().lower() + "%")

    wsql = " AND ".join([p for p in parts if p])
    # sort
    sort_cols = {
        "shipment_id": "shipment_id", "status": sq.STATUS_EXPR,
        "status_group": sq.GROUP_EXPR, "delivery_hub": "delivery_hub",
        "current_hub": "current_hub", "bag_id": "bag_id",
        "total_price": "total_price", "number_of_attempts":
            "number_of_attempts", "days_in_transit": "days_in_transit",
        "hours_to_promise": "hours_to_promise", "items_count": "items_count",
        "hours_since_update": "hours_since_update",
        "bag_shipments_in_batch": "bag_shipments_in_batch",
        "latest_update_time": "latest_update_time",
        "delivery_pincode": "delivery_pincode",
        # ⚠️ (10-Dec round-13) ITEM NAME sort (items table se join).
        "item_names": sq.ITEM_NAMES_SQL,
    }
    col = sort_cols.get(str(sort or "shipment_id"), "shipment_id")
    direction = "DESC" if str(order or "asc").lower() == "desc" else "ASC"
    # ⚠️ (09-Dec) BUG FIX: sirf sort column ORDER BY me daalne se
    #    pagination UNSTABLE thi - sort column non-unique hai (status,
    #    status_group, delivery_hub...) aur SQLite tie order guarantee
    #    nahi karta -> same row 2 pages pe aa sakta tha ya kisi page
    #    se GAYAB ho sakta tha (78k+ rows pe telecaller ko orders
    #    chhoot jate the). Ab unique tiebreaker (shipment_id) jod diya.
    if col.strip().lower() == "shipment_id":
        return wsql, args, "shipment_id %s" % direction
    return wsql, args, "%s %s, shipment_id ASC" % (col, direction)


def query(q=None, status=None, group=None, hub=None, tier=None,
          stype=None, delivered=None, promise=None, bag=None,
          attempts=None, days=None, from_date=None, to_date=None,
          sort="shipment_id", order="asc", page=1, per_page=50,
          show_hidden=False):
    """Filter + sort + paginate shipments (SQL - fast + low RAM).

    `show_hidden=True` -> exclusion rules ignore (hidden data dekho).
    """
    load()
    wsql, args, order_sql = _shipment_filter(
        q=q, status=status, group=group, hub=hub, tier=tier, stype=stype,
        delivered=delivered, promise=promise, bag=bag, attempts=attempts,
        days=days, from_date=from_date, to_date=to_date, sort=sort, order=order,
        show_hidden=show_hidden)

    total = sq.shipment_count(wsql, args)
    # ⚠️ (12-Dec round-27) DEFENSIVE: per_page / page kabhi bhi raw int
    #    se parse nahi hue (non-numeric value -> ValueError -> HTTP 500).
    try:
        _pp_raw = int(per_page or 0)
    except Exception:
        _pp_raw = 0
    try:
        _pg_raw = int(page or 1)
    except Exception:
        _pg_raw = 1
    if _pp_raw == 0:
        # ⚠️ (09-Dec) `limit=0` pehle "no LIMIT" tha (poora table RAM
        #    me) - ab `limit=None` = unlimited (SQLite LIMIT -1).
        rows, _ = sq.query_shipments(wsql, args, order_sql, limit=None)
        fill_item_names(rows)
        return {"total": total, "page": 1, "per_page": total,
                "pages": 1, "rows": rows}
    per_page = max(1, min(_pp_raw or 50, 500))
    page = max(1, _pg_raw)
    start = (page - 1) * per_page
    rows, _ = sq.query_shipments(wsql, args, order_sql, limit=per_page,
                                 offset=start)
    # ⚠️ (10-Dec round-13) ITEM NAME column - rows me item_names bhar do.
    fill_item_names(rows)
    return {"total": total, "page": page, "per_page": per_page,
            "pages": (total + per_page - 1) // per_page, "rows": rows}


def shipment_item_names_map():
    """{sid: "item1 | item2"} - poore dataset ka (2 min cache).

    ⚠️ (10-Dec round-13) shipments row_json me item_names NAHI hota -
       items table me hota hai. OUR AREAS / item search ko chahiye.
    """
    hit = _cache_get("shipment_item_names")
    if hit is not None:
        return hit
    load()
    out = {}
    for it in items():
        sid = it.get("shipment_id")
        if not sid:
            continue
        nm = it.get("item_description") or it.get("item_type") or ""
        if not nm:
            continue
        nm = str(nm).strip()
        if not nm:
            continue
        cur = out.get(sid)
        if cur is None:
            out[sid] = nm
        elif nm not in cur.split(" | "):
            out[sid] = cur + " | " + nm
    return _cache_set("shipment_item_names", out)


def fill_item_names(rows):
    """Rows me 'item_names' bhar do (batch query)."""
    rows = rows or []
    if not rows:
        return rows
    ids = [str(r.get("shipment_id") or "") for r in rows]
    if len(ids) <= 3000:
        names = sq.item_names_map(ids)
    else:
        names = shipment_item_names_map()
    for r in rows:
        sid = str(r.get("shipment_id") or "")
        if r.get("item_names"):
            continue
        r["item_names"] = names.get(sid, "")
    return rows


def query_iter(q=None, status=None, group=None, hub=None, tier=None,
               stype=None, delivered=None, promise=None, bag=None,
               attempts=None, days=None, from_date=None, to_date=None,
               sort="shipment_id", order="asc"):
    """Same filters as query(), but rows STREAM from SQL (RAM low).

    Exports (CSV / TXT / JSON / Excel) isse use karte hain - poora dataset
    RAM me aane ki zaroorat nahi.
    """
    load()
    wsql, args, order_sql = _shipment_filter(
        q=q, status=status, group=group, hub=hub, tier=tier, stype=stype,
        delivered=delivered, promise=promise, bag=bag, attempts=attempts,
        days=days, from_date=from_date, to_date=to_date, sort=sort, order=order)
    return sq.iter_shipments(wsql, args, order=order_sql)


def query_count(q=None, status=None, group=None, hub=None, tier=None,
                stype=None, delivered=None, promise=None, bag=None,
                attempts=None, days=None, from_date=None, to_date=None):
    """Matching rows ka count (export header me dikhane ke liye)."""
    load()
    wsql, args, _ = _shipment_filter(
        q=q, status=status, group=group, hub=hub, tier=tier, stype=stype,
        delivered=delivered, promise=promise, bag=bag, attempts=attempts,
        days=days, from_date=from_date, to_date=to_date)
    return sq.shipment_count(wsql, args)


def hub_counts():
    """{delivery_hub: shipment count} (SQL se - RAM low)."""
    load()
    w, p = _exclusion_sql("shipments")
    return sq.hub_counts(w, p)


# ── short cache (dashboard aggregates) ────────────────────────────────────
# Overview + facets + item-groups me 8-9 full SQL scans hote hain (68k rows)
# - har page load pe 5-8 second lag dete the. Ab 2 minute ke liye cache
# hota hai (exclusion rules ya data change hone par turant invalid).
_CACHE_TTL = 120
_cache = {"sig": None, "entries": {}}


def _rules_sig():
    # ⚠️ DB path bhi shaamil hai - cache ek DB ka hai, doosre DB ka nahi
    return (str(sq.DB_FILE), tuple(excluded_prefixes()),
            tuple(excluded_pos4()),
            tuple(excluded_statuses()), bool(exclude_rto()))


def _cache_get(key):
    sig = _rules_sig()
    if _cache["sig"] != sig:
        _cache["entries"] = {}
        _cache["sig"] = sig
        return None
    ent = _cache["entries"].get(key)
    if not ent:
        return None
    ts, val = ent
    if (time.time() - ts) > _CACHE_TTL:
        _cache["entries"].pop(key, None)
        return None
    return val


def _cache_set(key, value):
    _cache["sig"] = _rules_sig()
    _cache["entries"][key] = (time.time(), value)
    return value


def clear_cache():
    """Data change ke baad cache khaali karo."""
    _cache["sig"] = None
    _cache["entries"] = {}
    # bags.json merge_bags() se bahar se update ho sakta hai; stale bag
    # metadata ko next load() tak retain mat karo.
    _state["bags"] = []
    _state["bag_index"] = {}


_BREAKDOWN = {"value": None, "at": 0.0, "running": False, "error": ""}


def _breakdown_compute():
    """Breakdown ka asli (O(N)) computation."""
    prefixes, pos4 = exclusion_rules()
    sts = settings_mod.exclude_statuses()
    rto = settings_mod.exclude_rto()
    sel = ["COUNT(*) AS total"]
    params = []
    for i, p in enumerate(prefixes or []):
        sel.append("SUM(CASE WHEN UPPER(shipment_id) LIKE ? THEN 1 ELSE 0 END)"
                   " AS p%d" % i)
        params.append(p + "%")
    for i, ch in enumerate(pos4 or []):
        sel.append("SUM(CASE WHEN SUBSTR(UPPER(shipment_id),4,1) = ? "
                   "THEN 1 ELSE 0 END) AS c%d" % i)
        params.append(ch)
    for i, stt in enumerate(sts or []):
        sel.append("SUM(CASE WHEN %s = ? THEN 1 ELSE 0 END) AS s%d"
                   % (sq.STATUS_EXPR, i))
        params.append(stt)
    row = {}
    try:
        conn = sq.connect(sq.DB_FILE)
        r = conn.execute("SELECT %s FROM shipments" % ", ".join(sel),
                         params).fetchone()
        row = {k: r[k] for k in r.keys()} if r is not None else {}
    except Exception:
        row = {}
    total = int(row.get("total") or 0)
    by_prefix = {}
    for i, p in enumerate(prefixes or []):
        by_prefix[p] = int(row.get("p%d" % i) or 0)
    by_pos4 = {}
    for i, ch in enumerate(pos4 or []):
        by_pos4[ch] = int(row.get("c%d" % i) or 0)
    by_status = {}
    for i, stt in enumerate(sts or []):
        by_status[stt] = int(row.get("s%d" % i) or 0)
    w, p = _exclusion_sql("shipments")
    vis = sq.shipment_count(w, p) if w else total
    hidden = max(0, total - vis)
    out = {"total": total, "hidden": hidden,
           "visible": max(0, total - hidden),
           "prefixes": prefixes or [], "pos4": pos4 or [],
           "statuses": sts or [], "exclude_rto": bool(rto),
           "by_prefix": by_prefix, "by_pos4": by_pos4,
           "by_status": by_status,
           "rules": bool(prefixes or pos4 or sts or rto)}
    return out


def _breakdown_refresh_bg():
    """Background me breakdown compute karo (request block nahi)."""
    with _lock:
        if _BREAKDOWN["running"]:
            return False
        _BREAKDOWN["running"] = True

    def run():
        try:
            out = _breakdown_compute()
            _cache_set("exclusion_breakdown", out)
            with _lock:
                _BREAKDOWN["value"] = out
                _BREAKDOWN["at"] = time.time()
                _BREAKDOWN["error"] = ""
        except Exception as e:
            with _lock:
                _BREAKDOWN["error"] = "%s: %s" % (type(e).__name__, e)
        finally:
            with _lock:
                _BREAKDOWN["running"] = False

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return True
    except Exception:
        with _lock:
            _BREAKDOWN["running"] = False
        return False


def exclusion_breakdown():
    """Kaunsa rule kitne shipments hide kar raha hai.

    ⚡ (08-Dec) #2: ye calculation poore table ka SCAN karti hai
    (per-rule counts) -> crores of rows par MINUTES. Ye HAR
    /api/shipments request par call hoti thi -> page hang.

    Ab: cache hit -> turant. Cache stale -> BACKGROUND me refresh +
    purana (thoda purana) value turant return. Request kabhi block
    nahi hota.
    """
    prefixes, pos4 = exclusion_rules()
    sts = settings_mod.exclude_statuses()
    rto = settings_mod.exclude_rto()
    hit = _cache_get("exclusion_breakdown")
    if hit is not None:
        return hit
    with _lock:
        old = _BREAKDOWN["value"]
    if old is not None:
        _breakdown_refresh_bg()
        old = dict(old)
        old["stale"] = True
        return old
    # pehli baar - background me compute karo, abhi minimal data do
    _breakdown_refresh_bg()
    return {"total": 0, "hidden": 0, "visible": 0,
            "prefixes": prefixes or [], "pos4": pos4 or [],
            "statuses": sts or [], "exclude_rto": bool(rto),
            "by_prefix": {}, "by_pos4": {}, "by_status": {},
            "rules": bool(prefixes or pos4 or sts or rto),
            "computing": True}


def facets():
    """Distinct values + counts for filter dropdowns."""
    load()
    hit = _cache_get("facets")
    if hit is not None:
        return hit
    w, p = _exclusion_sql("shipments")
    return _cache_set("facets", sq.facets_sql(w, p))


def query_items(q=None, status=None, group=None, hub=None, stype=None,
                order=None, order_id=None, shipment_id=None,
                page=1, per_page=50):
    """Filter + paginate ITEM rows (SQL - poori list RAM me nahi aati)."""
    load()
    status = status or []
    group = group or []
    hub = hub or []
    stype = stype or []
    for name, val in (("status", status), ("group", group),
                      ("hub", hub), ("type", stype)):
        if isinstance(val, str):
            if name == "status":
                status = [val]
            elif name == "group":
                group = [val]
            elif name == "hub":
                hub = [val]
            else:
                stype = [val]
    where, params = _items_listing_sql()
    parts = [where] if where else []
    args = list(params)

    def in_clause(expr, values):
        marks = ",".join("?" for _ in values)
        parts.append("%s IN (%s)" % (expr, marks))
        args.extend(values)

    if status:
        in_clause(sq.ITEM_STATUS_EXPR, status)
    if group:
        in_clause(sq.ITEM_GROUP_EXPR, group)
    if hub:
        in_clause("delivery_hub", hub)
    if stype:
        in_clause("item_type", stype)
    if order_id:
        parts.append("order_id = ?")
        args.append(str(order_id))
    if shipment_id:
        parts.append("shipment_id = ?")
        args.append(str(shipment_id))
    if q:
        parts.append("q LIKE ?")
        args.append("%" + str(q).strip().lower() + "%")
    wsql = " AND ".join([p for p in parts if p])
    sort_cols = {"item_type": "item_type", "shipment_id": "shipment_id",
                 "status": sq.ITEM_STATUS_EXPR, "hub": "delivery_hub",
                 "item_price": "item_price", "total_price": "total_price",
                 "order_id": "order_id"}
    col = sort_cols.get(str(order or "rowid"), "rowid")
    direction = "DESC" if str(order or "").lower() == "desc" else "ASC"
    if col == "rowid":
        order_sql = "item_key ASC"
    else:
        # ⚠️ (09-Dec) BUG FIX: unique tiebreaker (item_key) joda -
        #    sort column non-unique hai to pagination UNSTABLE thi
        #    (rows 2 page pe ya kisi page se missing).
        order_sql = "%s %s, item_key ASC" % (col, direction)
    total = sq.item_count(wsql, args)
    shipment_total = sq.item_shipment_count(wsql, args)
    if int(per_page or 0) == 0:
        # ⚠️ (09-Dec) `limit=0` pehle "no LIMIT" tha (poora table RAM
        #    me) - ab `limit=None` = unlimited (SQLite LIMIT -1).
        rows, _ = sq.query_items(wsql, args, order_sql, limit=None)
        return {"total": total, "shipment_total": shipment_total,
                "page": 1, "per_page": total,
                "pages": 1, "rows": rows}
    per_page = max(1, min(int(per_page or 50), 500))
    page = max(1, int(page or 1))
    start = (page - 1) * per_page
    rows, _ = sq.query_items(wsql, args, order_sql, limit=per_page,
                             offset=start)
    return {"total": total, "shipment_total": shipment_total,
            "page": page, "per_page": per_page,
            "pages": (total + per_page - 1) // per_page, "rows": rows}


def item_facets():
    """Item-level distinct values + counts."""
    load()
    w, p = _items_listing_sql()
    return sq.item_facets_sql(w, p)


def all_shipment_ids():
    """Sirf tracking IDs (RAM-light)."""
    load()
    return list(sq.shipment_ids(*_exclusion_sql("shipments")))


def all_item_ids():
    """Sirf item keys (RAM-light)."""
    load()
    conn = sq.connect(sq.DB_FILE)
    w, p = _items_listing_sql()
    sql = "SELECT item_key FROM items"
    if w:
        sql += " WHERE " + w
    try:
        return [r[0] for r in conn.execute(sql, list(p))]
    except Exception:
        return []


def overview():
    """Dashboard aggregates."""
    load()
    hit = _cache_get("overview")
    if hit is not None:
        return hit
    w, p = _exclusion_sql("shipments")
    total = sq.shipment_count(w, p)
    # Dashboard "Items" counter shipment-wise hai. Ek shipment me multiple
    # line items ho sakte hain; unhe sum karne se Items > Shipments ka
    # duplicate mismatch dikhta tha (live: 1,148 shipments / 1,213 lines).
    iw, ip = _items_listing_sql()
    item_rows = sq.item_count(iw, ip)
    item_shipments = sq.item_shipment_count(iw, ip)
    m = dict(load()["meta"])
    groups = sq.group_counts(w, p)
    stc = sq.status_counts(w, p)
    facets_all = sq.facets_sql(w, p)
    hubs = facets_all.get("hub") or []
    tiers = facets_all.get("tier") or []
    types = facets_all.get("type") or []
    conn = sq.connect(sq.DB_FILE)
    cod = 0.0
    deliv = 0
    nd = 0
    miss = 0
    late = 0
    buckets = {"0-1": 0, "1-3": 0, "3-7": 0, "7-14": 0, "14+": 0}
    sql = ("SELECT SUM(IFNULL(total_price,0)) AS cod, "
           "SUM(CASE WHEN %s='Delivered' OR is_delivered='YES' THEN 1 ELSE 0 END)"
           " AS deliv, SUM(CASE WHEN %s='NOT_FOUND' THEN 1 ELSE 0 END) AS miss, "
           "SUM(CASE WHEN promise_met='NO' THEN 1 ELSE 0 END) AS late, "
           "SUM(CASE WHEN IFNULL(days_in_transit,0)<1 THEN 1 ELSE 0 END) AS b1, "
           "SUM(CASE WHEN IFNULL(days_in_transit,0)>=1 AND "
           "IFNULL(days_in_transit,0)<3 THEN 1 ELSE 0 END) AS b2, "
           "SUM(CASE WHEN IFNULL(days_in_transit,0)>=3 AND "
           "IFNULL(days_in_transit,0)<7 THEN 1 ELSE 0 END) AS b3, "
           "SUM(CASE WHEN IFNULL(days_in_transit,0)>=7 AND "
           "IFNULL(days_in_transit,0)<14 THEN 1 ELSE 0 END) AS b4, "
           "SUM(CASE WHEN IFNULL(days_in_transit,0)>=14 THEN 1 ELSE 0 END) "
           "AS b5, COUNT(DISTINCT IFNULL(bag_id,'')) AS bags "
           "FROM shipments"          # ⚠️ (09-Dec) BUG FIX: "FROM shipments"
           #    MISSING tha! SQL "no such column: total_price" fail hota
           #    tha aur `except Exception` sab ZERO kar deta tha ->
           #    dashboard ka COD total / delivered / ageing / bags sab 0
           #    dikhta tha (galat, khaufnaak - admin ko lagta sab theek hai)
           % (sq.STATUS_EXPR, sq.STATUS_EXPR))
    if w:
        sql += " WHERE " + w
    try:
        r = conn.execute(sql, list(p)).fetchone()
        cod = float(r["cod"] or 0)
        deliv = int(r["deliv"] or 0)
        miss = int(r["miss"] or 0)
        late = int(r["late"] or 0)
        buckets = {"0-1": int(r["b1"] or 0), "1-3": int(r["b2"] or 0),
                   "3-7": int(r["b3"] or 0), "7-14": int(r["b4"] or 0),
                   "14+": int(r["b5"] or 0)}
        unique_bags = int(r["bags"] or 0)
    except Exception as e:
        # ⚠️ (09-Dec) pehle `except: unique_bags = 0` chup-chaap sab zero
        #    kar deta tha. Ab error log hota hai (zero se behtar).
        try:
            print("[STORE] overview aggregate failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
        except Exception:
            pass
        unique_bags = 0
    nd = max(0, total - deliv - miss)
    bs = bag_summary()
    return _cache_set("overview", {
        "total": total,
        "found": total - miss,
        "delivered": deliv,
        "non_delivered": nd,
        "missing": miss,
        "cod_total": round(cod, 2),
        "unique_bags": unique_bags,
        "items": item_shipments,
        "item_rows": item_rows,
        "promise_late": late,
        "groups": sorted(groups.items(), key=lambda kv: -kv[1]),
        "hubs": sorted(hubs, key=lambda kv: -kv[1])[:40],
        "tiers": sorted(tiers, key=lambda kv: -kv[1]),
        "types": sorted(types, key=lambda kv: -kv[1]),
        "ageing": buckets,
        "has_detail": has_detail(),
        "meta_generated": m.get("generated"),
        "source": m.get("source"),
        "bulk_bags": bs["bags"],
        "bulk_bag_links": bs["links"],
        "bulk_bag_shipments": bs["unique_shipments"],
        "excluded_prefixes": excluded_prefixes(),
        "hidden_shipments": hidden_shipment_count(),
        # ⚠️ (09-Dec) "tracking IDs hidden" = SHIPMENT rows (tracking IDs).
        #    Pehle yahan hidden_count() (shipments + ITEM rows) daala tha
        #    -> UI "2612 tracking ID(s) hidden" dikha rahi thi jabki sirf
        #    18 tracking IDs hide hue (2,594 item rows bhi hide hue).
        #    Ab: hidden_tracking_ids = tracking IDs, hidden_item_rows = items.
        "hidden_tracking_ids": hidden_shipment_count(),
        "hidden_item_rows": max(0, hidden_count() - hidden_shipment_count()),
        "status_counts": stc,
    })


def bag_rows():
    """Group shipments by bag (from shipment data)."""
    load()
    bags = {}
    for s in sq.iter_shipments(*_exclusion_sql("shipments")):
        b = s.get("bag_id")
        if not b:
            continue
        e = bags.setdefault(b, {"bag_id": b, "bag_status": s.get("bag_status"),
                                 "shipments": [], "cod": 0.0,
                                 "hubs": set(), "groups": {}})
        e["shipments"].append(s.get("shipment_id"))
        try:
            e["cod"] += float(s.get("total_price") or 0)
        except Exception:
            pass
        if s.get("delivery_hub"):
            e["hubs"].add(s.get("delivery_hub"))
        g = s.get("status_group") or "UNKNOWN"
        e["groups"][g] = e["groups"].get(g, 0) + 1
    out = []
    for b, e in bags.items():
        out.append({
            "bag_id": b,
            "bag_status": e["bag_status"],
            "shipment_count": len(e["shipments"]),
            "cod": round(e["cod"], 2),
            "hubs": ", ".join(sorted(x for x in e["hubs"] if x)),
            "shipments": ", ".join(e["shipments"]),
            "groups": e["groups"],
        })
    out.sort(key=lambda x: -x["shipment_count"])
    return out


# ── ITEM MATCHING (same item, size/quantity ignore) ────────────────────
def _all_item_groups():
    """Item groups (full) - 30 second cache (110k items scan bhaari hai)."""
    hit = _cache_get("item_groups")
    if hit is not None:
        return hit
    load()
    # sirf zaruri fields ka light map (poori rows RAM me nahi)
    by_ship = {}
    for s in sq.iter_shipments(*_exclusion_sql("shipments")):
        by_ship[s.get("shipment_id")] = (s.get("delivery_hub"),
                                         s.get("total_price"),
                                         s.get("status_group") or "UNKNOWN")
    buckets = {}
    for it in items():
        # ⚠️ (10-Dec) BUG FIX: pehle item_type PEHLE use hota tha ->
        #   "ext_sps" / "General" / "Packages" jaise TYPE values hi
        #   "product name" ban gaye -> ITEM LIST sirf 66 groups /
        #   260 shipments dikhati thi aur keyword search ("japan",
        #   "patch") 0 result deta tha. Ab DESCRIPTION (asli product
        #   naam) PEHLE, item_type sirf fallback.
        name = (it.get("item_description") or it.get("item_type") or "").strip()
        if not name or matcher.is_noise(name):
            continue
        key = matcher.normalize_item(name) or name.lower()
        g = buckets.get(key)
        if g is None:
            g = buckets[key] = {"key": key, "variants": {}, "shipments": [],
                                "cod": 0.0, "hubs": {}, "groups": {},
                                "total_items": 0}
        g["variants"][name] = g["variants"].get(name, 0) + 1
        sid = it.get("shipment_id")
        if sid and sid not in g["shipments"]:
            g["shipments"].append(sid)
        g["total_items"] += 1
        hub, price, sg = by_ship.get(sid) or (None, 0, "UNKNOWN")
        try:
            g["cod"] += float(price or 0)
        except Exception:
            pass
        if hub:
            g["hubs"][hub] = g["hubs"].get(hub, 0) + 1
        g["groups"][sg] = g["groups"].get(sg, 0) + 1

    out = []
    for g in buckets.values():
        g["count"] = len(g["shipments"])
        g["variants"] = sorted(
            [{"name": k, "count": v, "title": matcher.clean_title(k)}
             for k, v in g["variants"].items()], key=lambda x: -x["count"])
        g["title"] = matcher.clean_title(g["variants"][0]["name"])
        # ⚠️ (10-Dec round-13) AUTO COUNT - is EXACT name wale items/orders
        #    kitne hain (same-name match count).
        g["same_name_count"] = int(g["variants"][0]["count"] or 0)
        g["same_name"] = g["variants"][0]["name"]
        g["name_count"] = len(g["variants"])
        g["cod"] = round(g["cod"], 2)
        g["hubs"] = sorted(g["hubs"].items(), key=lambda kv: -kv[1])[:8]
        g["groups"] = sorted(g["groups"].items(), key=lambda kv: -kv[1])
        out.append(g)
    out.sort(key=lambda g: (-g["count"], g["title"].lower()))
    return _cache_set("item_groups", out)


def item_groups(q=None, min_count=1, keywords=None):
    """Items ko 'same product' groups me jodo (size/qty ignore).

    q        -> simple text filter (title / variant me substring)
    keywords -> list of keywords; har keyword name me hona chahiye (AND)

    Return: [{key, title, count, variants[], shipments[], cod, hubs[], groups[]}]
    """
    out = list(_all_item_groups())
    if q:
        ql = q.strip().lower()
        out = [g for g in out
               if ql in g["key"] or ql in g["title"].lower()
               or any(ql in v["name"].lower() for v in g["variants"])]
    if keywords:
        kws = [str(k).strip().lower() for k in keywords if str(k or "").strip()]
        if kws:
            def _hit(g):
                # ⚠️ (10-Dec round-13) STRICT - normalized `key` nahi,
                #    ASLI item naam (variants) + clean title. Isse
                #    "Diabetic Patches" sirf wahi items me match karta hai.
                # ⚠️ (10-Dec round-14) WHOLE WORD / PHRASE - "diabetic"
                #    "Prediabetic" me match NAHI karega.
                hay = ("%s %s" % (g["title"],
                                  " ".join(v["name"] for v in g["variants"]))
                       ).lower()
                return all(phrasematch.hit(hay, k) for k in kws)
            out = [g for g in out if _hit(g)]
    if min_count:
        out = [g for g in out if g["count"] >= int(min_count)]
    out.sort(key=lambda g: (-g["count"], g["title"].lower()))
    return out


def item_match_summary():
    """Item-match ke top-level numbers."""
    groups = item_groups()
    multi = [g for g in groups if g["count"] > 1]
    return {
        "groups": len(groups),
        "multi_groups": len(multi),
        "multi_shipments": sum(g["count"] for g in multi),
        "single_groups": len(groups) - len(multi),
        "top": [{"title": g["title"], "count": g["count"]} for g in groups[:12]],
    }


# ── BULK BAG SEARCH dataset (data/bags.json) ──────────────────────────
def bag_dataset():
    """Bags from bulk bag search + shipment->bags index."""
    st = load()
    return st["bags"], st["bag_index"]


def hidden_status_ids():
    """Shipment IDs jo STATUS / RTO rule se hidden hain (cached set).

    ⚡ (08-Dec) pehle `bag_visible_ids()` har shipment ID ke liye alag
    SQL query maarata tha (12,766 bags / 508k links -> 2.8s per pass!).
    Ab ek query + 120s cache.

    ⚡ (08-Dec) #2: ye query poora table SCAN karti thi (STATUS_EXPR
    expression) -> crores of rows par MINUTES. Ab `hidstat_ship` side
    table se padhti hai (index backed) + ingest ke time incrementally
    maintain hoti hai.
    """
    hit = _cache_get("hidden_status_ids")
    if hit is not None:
        return hit
    if not (excluded_statuses() or exclude_rto()):
        return _cache_set("hidden_status_ids", set())
    out = set()
    try:
        out = sq.hidden_status_ids()
    except Exception:
        out = set()
    # ⚠️ (09-Dec) BUG FIX: `hidstat_ship` me IDs VERBATIM store hoti hain
    #    par callers UPPER-CASE karke compare karte hain ("ac" vs "AC")
    #    -> koi bhi mixed-case ID ho to status/RTO exclusion CHHOOT
    #    jati thi aur hidden shipment VISIBLE dikh jata tha.
    #    Ab dono taraf normalize.
    out = set(str(x).strip().upper() for x in (out or set()))
    return _cache_set("hidden_status_ids", out)


# ── PER-BAG VISIBLE IDS (one pass + cache) ───────────────────────────────
# ⚠️ (08-Dec) /api/bags me visible IDs 2 baar calculate hote the (rows
# loop + bag_summary) - 12,766 bags / 508,656 links par ~3s. Ab EK pass
# hota hai aur result cache me rehta hai (rules / data_version / bags-list
# badalne par invalidate).
_VIS_MAP = {"sig": None, "map": {}, "bags": None, "checked": 0.0}
_VIS_CHECK_GAP = 2.0


def visible_map():
    """id(bag_dict) -> visible shipment IDs list (cached, one pass).

    ⚡ (08-Dec) /api/bags me 12,766 bags the - agar har bag ke liye
    signature dobara check hota to 12,766 DB queries + 51,000 file reads
    ho jaate. Isliye caller EK BAAR `visible_map()` le kar use kare.
    """
    bags, _index = bag_dataset()
    now = time.time()
    if (_VIS_MAP["sig"] is not None and _VIS_MAP["bags"] is bags
            and (now - _VIS_MAP["checked"]) < _VIS_CHECK_GAP):
        return _VIS_MAP["map"]
    sig = (_rules_sig(), sq.data_version(), id(bags))
    _VIS_MAP["checked"] = now
    prefixes, pos4 = exclusion_rules()
    sts = excluded_statuses()
    rto = exclude_rto()
    pfx = tuple(p for p in (prefixes or []) if p)
    p4 = set(ch for ch in (pos4 or []) if ch)
    hidden = hidden_status_ids() if (sts or rto) else None
    m = {}
    for b in bags:
        ids = b.get("shipment_ids") or []
        if not pfx and not p4 and hidden is None:
            m[id(b)] = list(ids)
            continue
        out = []
        for sid in ids:
            s = str(sid or "").strip().upper()
            if pfx and s.startswith(pfx):
                continue
            if p4 and len(s) >= 4 and s[3] in p4:
                continue
            if hidden is not None and s in hidden:
                continue
            out.append(sid)
        m[id(b)] = out
    _VIS_MAP["sig"] = sig
    _VIS_MAP["map"] = m
    _VIS_MAP["bags"] = bags          # ref hold -> id() reuse nahi hoga
    return m


def bag_visible_ids(bag, vmap=None):
    """Bag ke sirf visible (non-excluded) shipment IDs.

    ⚡ (08-Dec) fast path: `str.startswith(tuple)` + set lookups, aur poora
    dataset ek pass me compute + cache hota hai (508,656 links par 2.8s
    per pass -> ~0.9s ek pass, phir 0s).
    """
    m = vmap if vmap is not None else visible_map()
    hit = m.get(id(bag))
    if hit is not None:
        return hit
    # dataset me nahi hai (synthetic bag) - direct compute
    ids = bag.get("shipment_ids") or []
    prefixes, pos4 = exclusion_rules()
    sts = excluded_statuses()
    rto = exclude_rto()
    pfx = tuple(p for p in (prefixes or []) if p)
    p4 = set(ch for ch in (pos4 or []) if ch)
    hidden = hidden_status_ids() if (sts or rto) else None
    if not pfx and not p4 and hidden is None:
        return list(ids)
    out = []
    for sid in ids:
        s = str(sid or "").strip().upper()
        if pfx and s.startswith(pfx):
            continue
        if p4 and len(s) >= 4 and s[3] in p4:
            continue
        if hidden is not None and s in hidden:
            continue
        out.append(sid)
    return out


_BAG_SUMMARY = {"value": None, "sig": None, "running": False}


def _bag_summary_compute(vmap=None):
    """Aggregates for the bulk bag dataset (excluded IDs ke bina)."""
    bags, index = bag_dataset()
    if vmap is None:
        vmap = visible_map()
    st = {}
    src = {}
    dst = {}
    cur = {}
    links = 0
    visible = set()
    for b in bags:
        ids = bag_visible_ids(b, vmap)
        links += len(ids)
        visible.update(ids)
        st[b.get("bag_status") or "UNKNOWN"] = \
            st.get(b.get("bag_status") or "UNKNOWN", 0) + 1
        for key, d in (("source_hub_name", src), ("destination_hub_name", dst),
                       ("current_hub_name", cur)):
            v = b.get(key)
            if v:
                d[v] = d.get(v, 0) + 1
    return {
        "bags": len(bags),
        "links": links,
        "unique_shipments": len(visible),
        "multi_bag": sum(1 for v in index.values() if len(v) > 1),
        "status": sorted(st.items(), key=lambda kv: -kv[1]),
        "source_hubs": sorted(src.items(), key=lambda kv: -kv[1]),
        "dest_hubs": sorted(dst.items(), key=lambda kv: -kv[1]),
        "current_hubs": sorted(cur.items(), key=lambda kv: -kv[1]),
    }


def _bag_summary_refresh_bg():
    with _lock:
        if _BAG_SUMMARY["running"]:
            return False
        _BAG_SUMMARY["running"] = True

    def run():
        try:
            out = _bag_summary_compute()
            # ⚠️ lock ke andar `bag_dataset()` call NAHI karna (deadlock).
            # signature pehle nikaal lo.
            try:
                sig = (sq.data_version(), id(_state.get("bags")))
            except Exception:
                sig = None
            with _lock:
                _BAG_SUMMARY["value"] = out
                _BAG_SUMMARY["sig"] = sig
        except Exception:
            pass
        finally:
            with _lock:
                _BAG_SUMMARY["running"] = False

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return True
    except Exception:
        with _lock:
            _BAG_SUMMARY["running"] = False
        return False


def warm_bag_summary():
    """Startup par bag summary calculate karo (warm-up thread me, sync).

    Isse pehla `/api/bags` request bhi asli numbers dikhata hai
    ( warna placeholder "computing" chala jaata).
    """
    try:
        out = _bag_summary_compute()
        bags = _state.get("bags")
        with _lock:
            _BAG_SUMMARY["value"] = out
            _BAG_SUMMARY["sig"] = (sq.data_version(), id(bags))
        return True
    except Exception:
        return False


def bag_summary(vmap=None):
    """Aggregates for the bulk bag dataset (excluded IDs ke bina).

    ⚡ (08-Dec) #3: ye calculation POORE dataset ka link-count karti hai
    (O(total links)) -> crores of rows par minute le sakti thi. Ab:
      * cache hit  -> turant
      * cache stale -> BACKGROUND me refresh + purana value turant
    Request kabhi block nahi hota.
    """
    bags, _index = bag_dataset()
    sig = (sq.data_version(), id(bags))
    with _lock:
        if _BAG_SUMMARY["sig"] == sig and _BAG_SUMMARY["value"] is not None:
            return _BAG_SUMMARY["value"]
        old = _BAG_SUMMARY["value"]
    if old is not None:
        _bag_summary_refresh_bg()
        out = dict(old)
        out["stale"] = True
        return out
    _bag_summary_refresh_bg()
    return {"bags": len(bags), "links": 0, "unique_shipments": 0,
            "multi_bag": 0, "status": [], "source_hubs": [], "dest_hubs": [],
            "current_hubs": [], "computing": True}
