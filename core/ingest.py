"""INGEST - TMS results ko app ke data files me MERGE karta hai.

Har naya result purane data ke saath merge hota hai (replace + append),
isliye app ka dataset kabhi overwrite nahi hota - sirf badhta hai.

Files:
  data/shipments.json          (public, PII-free)
  data/items.json              (public)
  data/bags.json               (public)
  data/meta.json               (public)
  data/private/detail_pii.json (PII, gitignored)
  data/private/bridge.json     (bridge numbers, gitignored)
"""
import json
import os
import re
import sys
import threading
import time
from collections import Counter

try:
    from core import bagdata, bridgevalid, paths, sq
    from core import isttime
except ImportError:                     # direct module import
    from . import bagdata, paths, sq  # type: ignore
    from . import bridgevalid  # type: ignore
    from . import isttime  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# ── SAFE WRITES ──────────────────────────────────────────────────────────
# ⚠️ Data-loss fix: pehle har writer same fixed ".tmp" file use karta tha.
# Do threads (bulk import + bag follow + bulk pull) ek saath likhte the to
# tmp file corrupt hota tha, agli read fail hoti thi aur poori shipments
# file sirf ek chunk tak gir jaati thi.
# Ab: (1) har writer ka apna unique tmp file, (2) file lock (thread +
# process level), (3) purana file padh na sake to likhta hi nahi - data
# kabhi wipe nahi hoga.
_write_lock = threading.RLock()


def _tmp_name(path):
    return "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())


class _FileLock:
    """Cross-process file lock - POSIX (fcntl) ya Windows (msvcrt).

    ⚠️ (09-Dec) BUG FIX: pehle sirf `fcntl` try hota tha aur import
       fail hone par chup-chaap `pass` ho jata tha - matlab WINDOWS par
       ye class bilkul NO-OP thi (koi lock nahi!). Docstring me "safe
       fallback on Windows" likha tha par fallback me koi exclusion
       hi nahi thi. Ab Windows par `msvcrt.locking` use hota hai.
       (Production server Linux hai - wahan fcntl chalta hai - par
       local dev me race real tha.)
    """

    def __init__(self, path):
        self.path = path + ".lock"
        self.fh = None
        self._win = False

    def __enter__(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        except Exception:
            pass
        try:
            self.fh = open(self.path, "a+")
        except Exception:
            self.fh = None
            return self
        if self.fh is None:
            return self
        # POSIX pehle (server Linux)
        try:
            import fcntl
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
            return self
        except ImportError:
            pass
        except Exception:
            pass
        # Windows fallback - msvcrt byte-range lock
        try:
            import msvcrt
            self.fh.seek(0)
            self.fh.write("0")
            self.fh.flush()
            self.fh.seek(0)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_LOCK, 1)
            self._win = True
        except Exception:
            # lock nahi mila - kam se kam WARN (chup-chaap nahi)
            try:
                print("[INGEST] WARNING: file lock unavailable for %s "
                      "(cross-process exclusion nahi hai)"
                      % self.path, flush=True)
            except Exception:
                pass
        return self

    def __exit__(self, *a):
        if self.fh:
            try:
                if self._win:
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self.fh.close()
            except Exception:
                pass
            self.fh = None
        return False


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _read_strict(path):
    """File hai par padhi nahi ja sakti -> None (data wipe se bachao)."""
    if not os.path.exists(path):
        return {}
    try:
        if os.path.getsize(path) == 0:
            return {}
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return None


def _write_json(path, obj, indent=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = _tmp_name(path)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _write_compact(path, obj):
    """Bade data files compact likho (repo size + load time)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = _tmp_name(path)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


# payment transaction identifiers -> public repo me NAHI
TXN_FIELDS = ("pay_txn_id", "pay_txn_time", "pay_amount", "pay_refund")

# customer PII -> public repo me NAHI (defensive strip)
PII_FIELDS = ("customer_name", "customer_address", "address1", "address2",
              "receiver_name", "receiver_address", "cs_notes_customer")

# Hub names me kabhi kabhi store-owner ka personal name hota hai:
#   SP_201301_RAJESH_MAURYA_KIRANA_STORE_259774_KIRANA
# Public repo me naam hata do (pincode + store code rehne do - filtering
# waise hi kaam karegi, sirf naam ki jagah generic token).
HUB_FIELDS = ("delivery_hub", "current_hub", "first_assigned_hub",
              "first_recieve_hub", "source_hub_name", "destination_hub_name",
              "current_hub_name")
HUB_NAME_RE = re.compile(
    r"^(SP_\d+)_([A-Z]+(?:_[A-Z]+)*)_(STORE_\d+.*)$")


def _scrub_hub_name(name):
    """SP_<pin>_<PERSON_NAME>_STORE_<code> -> SP_<pin>_STORE_<code>"""
    if not name or not isinstance(name, str):
        return name
    m = HUB_NAME_RE.match(name)
    if not m:
        return name
    return "%s_%s" % (m.group(1), m.group(3))


def _sanitize_public(rows):
    """Public data file se txn identifiers + customer PII hata do."""
    for r in rows:
        for f in TXN_FIELDS:
            r.pop(f, None)
        for f in PII_FIELDS:
            r.pop(f, None)
        for f in HUB_FIELDS:
            if f in r:
                r[f] = _scrub_hub_name(r[f])
    return rows


def _recalc_meta(rows, meta):
    grp = Counter(s.get("status_group") or "UNKNOWN" for s in rows)
    stc = Counter(s.get("status") or "UNKNOWN" for s in rows)
    cod = 0.0
    for s in rows:
        try:
            cod += float(s.get("total_price") or 0)
        except Exception:
            pass
    meta = dict(meta or {})
    meta.update({
        "generated": isttime.stamp(),
        "total": len(rows),
        "found": sum(1 for s in rows if s.get("status") != "NOT_FOUND"),
        "missing": sum(1 for s in rows if s.get("status") == "NOT_FOUND"),
        "delivered": sum(1 for s in rows if s.get("is_delivered") == "YES"),
        "non_delivered": sum(1 for s in rows
                             if s.get("is_delivered") == "NO"
                             and s.get("status") != "NOT_FOUND"),
        "cod_total": round(cod, 2),
        "unique_bags": len(set(s.get("bag_id") for s in rows
                               if s.get("bag_id"))),
        "status_counts": dict(stc.most_common()),
        "group_counts": dict(grp.most_common()),
    })
    return meta


def _record_has_data(v):
    """Raw TMS record me koi MEANINGFUL SHIPMENT data hai ya sirf PII?

    ⚠️ (07-Dec) multi-track kabhi-kabir ek ID ke liye poora null record
       deta hai (`status: null, delivery_hub: null, ...`). Usse merge
       ek KHAALI shipments row bana deta tha - aur items table ka asli
       data us row ke peeche chhup jata tha.

       ⚠️ BUT customer detail (address) phir bhi save karna hai - is liye
       PII-only records alag se rakhte hain (sirf detail merge hoga).

    ⚠️ (09-Dec) BUG FIX: pehle PII keys (customer_info, receiver_info,
       seller_info, pickup_info...) bhi "shipment data" count hote the
       -> record me sirf customer info ho to bhi shipment row ban jata
       tha (status="", total_price=0) aur wo purane acche row ko
       overwrite kar deta tha. Ab PII keys alag hain - sirf wahi record
       PII-only hai.
    """
    # SHIPMENT data keys
    for k in ("status", "shipment_items", "delivery_hub", "current_hub",
              "bag_id", "hub_info", "source_hub_info", "assigned_hub_info",
              "events", "attributes", "eta_info", "number_of_attempts",
              "number_of_cd_attempts", "number_of_ncd_attempts",
              "obd_details", "doorstep_payment_details", "fe_app_notes",
              "shipment_type", "tier_type", "latest_update_time",
              "first_receive_time", "delivery_pincode"):
        if v.get(k):
            return True
    if v.get("total_price") is not None:
        try:
            if float(v.get("total_price") or 0) > 0:
                return True
        except Exception:
            return True
    return False


def merge_shipments(records, data_dir):
    """records: {tracking_id: raw TMS shipment record} -> merge into app data.

    ⚠️ Data SQLite me jaata hai (data/ekart.db):
      * shipments + items  -> ek hi indexed DB (RAM me poori list nahi)
      * customer contact   -> private/ekart_pii.db (web root ke BAHAR)

    Purana JSON (shipments.json) sirf FIRST-TIME migration ke liye tha.
    """
    from tools.build_data import build_detail, build_items, build_shipments
    records = records or {}
    if not records:
        return {"shipments": 0, "items": 0, "new": 0, "updated": 0}

    # ⚠️ EMPTY records skip karo (07-Dec): multi-track kabhi-kabir
    #    LANE_BUSY / relay issue ke karan ek ID ke liye `{"status": null,
    #    "delivery_hub": null, ...}` DETA HAI (record mila par fields null
    #    - ya multi-track empty aaya). Usse merge ek KHAALI shipments row
    #    bana deta tha - aur items table ka asli data (status / hub / COD)
    #    us row ke peeche chhup jata tha.
    #    Aisi row se behtar hai ki row bane hi na - `store.get_full()`
    #    items se pseudo row bana dega.
    #    ⚠️ BUT customer detail (address) phir bhi save karna hai - is liye
    #    PII-only records alag se rakhte hain (sirf detail merge hoga).
    _ship_recs = {}
    _pii_recs = {}
    for _k, _v in (records or {}).items():
        _v = _v or {}
        if not isinstance(_v, dict):
            continue
        if _record_has_data(_v):
            _ship_recs[_k] = _v
        else:
            _pii_recs[_k] = _v
    _empty = len(_pii_recs)
    if _empty:
        print("[INGEST] %d record(s) me shipment data nahi - "
              "sirf customer detail save hoga" % _empty, flush=True)
    records = _ship_recs
    if not records:
        # koi shipment row nahi - par customer detail save karo
        try:
            _det_only = build_detail({"results": _pii_recs})
            _pii_n = _merge_pii(_det_only)
        except Exception:
            _pii_n = 0
        return {"shipments": sq.shipment_count(), "items": sq.item_count(),
                "new": 0, "updated": 0, "pii": _pii_n,
                "skipped_empty": _empty}

    mt = {"shipments": records, "ids": sorted(records.keys())}
    new_rows = build_shipments(mt)
    new_items = build_items(mt)

    # public data se txn id + PII hata do
    _sanitize_public(new_rows)
    # hub rule: MPHub wale shipment "Marked RTO" ho jaate hain
    for r in new_rows:
        sq.apply_status_rules(r)

    # ⚠️ (09-Dec) BUG FIX: pehle do ALAG transactions the
    #    (`upsert_shipments` commit, phir `upsert_items` commit).
    #    Beech me crash/kill ho to shipments update ho chuke hote par
    #    items stale - aur visible/hidden side tables half-updated.
    #    Ab dono EK HI transaction me (atomic).
    res = sq.upsert_shipments_and_items(new_rows, new_items)
    try:
        from core import actlog
        actlog.note_event(
            "data",
            "ingest: %d shipment row(s) (%d new), %d item row(s), "
            "%d PII" % (int(res.get("total") or 0),
                        int(res.get("new") or 0),
                        len(new_items or []), len(records or {})),
            new=int(res.get("new") or 0),
            updated=int(res.get("updated") or 0),
            items=len(new_items or []))
    except Exception:
        pass

    # ── AUTO-PUSH: shipment se aayi nayi bag IDs sheet me ───────────────
    # Shipment records me bhi bag_id hota hai - ek naya bag ID yahan se
    # bhi aata hai (sirf bags.json se nahi).
    #
    # ⚠️ (09-Dec) GAP FIX: pehle sirf `new_rows` (BRAND-NEW rows) lete
    #    the. Ek shipment jo pehle bag_id ke BINA aaya (partial record)
    #    aur baad me UPDATE hua -> wo row nayi nahi thi -> uska bag ID
    #    KABHI sheet me nahi gaya (na hook se, na sweep se - sweep bhi
    #    sirf naye rowid dekhta hai). Ab SAARI incoming records dekhte
    #    hain (new + updated) - ledger duplicate filter karta hai.
    try:
        _bids = set()
        for _r in (new_rows or []):
            _b = str(_r.get("bag_id") or "").strip().upper()
            if _b:
                _bids.add(_b)
        for _rec in (records or {}).values():
            if not isinstance(_rec, dict):
                continue
            _b = str(_rec.get("bag_id") or "").strip().upper()
            if _b:
                _bids.add(_b)
            _bi = _rec.get("bag_info") or {}
            if isinstance(_bi, dict):
                _b = str(_bi.get("tracking_id") or "").strip().upper()
                if _b:
                    _bids.add(_b)
        if _bids:
            from core import allbagids
            allbagids.note_new(sorted(_bids))
    except Exception:
        pass

    # meta (counts SQLite se)
    meta = sq.meta_stats()
    meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
    try:
        _write_json(os.path.join(data_dir, "meta.json"), meta)
    except Exception:
        pass
    try:
        sq.set_meta("overview", meta)
    except Exception:
        pass

    # PII detail (private DB - web root ke bahar)
    # ⚠️ PII-only records bhi include karo (multi-track fail hua par
    #    detail aaya tha) - customer address save ho jaayega.
    _all_det = dict(records)
    _all_det.update(_pii_recs)
    det_new = build_detail({"results": _all_det})
    pii = _merge_pii(det_new)
    try:
        paths.trim_memory()
    except Exception:
        pass
    try:
        from core import store as _store
        _store.clear_cache()
    except Exception:
        pass

    # ── AUTO-SYNC: Naye shipments Google Sheet "Shipment" tab mein bhejo ──
    # Non-blocking: agar sheet down hai ya koi error ho toh ingest rukta nahi.
    try:
        from core import leads as _leads
        _leads.sync_shipments_to_sheet(tab="Shipment")
    except Exception:
        pass

    return {"shipments": meta["total"], "items": sq.item_count(),
            "new": res.get("new", 0), "updated": res.get("updated", 0),
            "pii": pii, "skipped_empty": _empty}


def _merge_pii(det_new):
    """Customer contact -> private SQLite DB (purana data kabhi mita nahi)."""
    if not det_new:
        return 0
    pairs = []
    for sid, rec in det_new.items():
        clean = {k: v for k, v in (rec or {}).items()
                 if v not in (None, "", [], {})}
        clean.pop("shipment_id", None)
        if not clean:
            # bilkul khaali record - entry banao hi nahi
            continue
        pairs.append((sid, clean))
    if not pairs:
        return 0
    try:
        sq.merge_detail_records(pairs)
    except Exception:
        return 0
    return len(pairs)


def merge_details(records, data_dir=None, compact=False):
    """Per-ID detail records -> PRIVATE PII DB (public rows nahi chhunte).

    `compact=True` se events/attributes chhute hain (bulk pull me ~19k IDs
    ke liye memory bachane ke liye) - customer contact block poora rehta hai.

    Purana data kabhi overwrite nahi hota: khaali field ka purana value
    (naam / address / pincode) bacha rehta hai.

    ⚠️ (09-Dec) BUG FIX: `records` ab LIST bhi accept karta hai.
       Pehle sirf DICT {sid: rec} chalta tha. Do callers (bulkimport,
       bagfollow) LIST bhejte the ({sid: rec} ki list) -> build_detail
       me `records.items()` AttributeError -> poora customer-detail
       phase pehli flush pe hi CRASH ho jata tha (customer contact kabhi
       store hi nahi hota tha).
    """
    from tools.build_data import build_detail
    records = records or {}
    if isinstance(records, list):
        # list of {sid: rec} (ya list of rec with shipment_id) -> dict
        d = {}
        for item in records:
            if isinstance(item, dict):
                if "shipment_id" in item and len(item) == 1:
                    continue
                sid = item.get("shipment_id")
                if sid:
                    d[str(sid)] = item
                    continue
                for k, v in item.items():
                    d[str(k)] = v
        records = d
    if not records:
        return {"pii": 0, "total": 0}
    det_new = build_detail({"results": records})
    if compact:
        for rec in det_new.values():
            rec.pop("events", None)
            rec.pop("attributes", None)
    pairs = []
    for sid, rec in det_new.items():
        # sirf filled fields rakho (memory + file size dono bache)
        clean = {k: v for k, v in (rec or {}).items()
                 if v not in (None, "", [], {})}
        clean.pop("shipment_id", None)
        if not clean:
            continue                  # khaali entry mat banao
        pairs.append((sid, clean))
    total = 0
    if pairs:
        try:
            r = sq.merge_detail_records(pairs)
            total = r.get("total", 0)
        except Exception:
            total = 0
    try:
        paths.trim_memory()
    except Exception:
        pass
    # ⚠️ (09-Dec) BUG FIX: pehle `pii` = INPUT records count (jinme se
    #    khaali wale bhi count hote the) aur `total` = poore DB ka row
    #    count (is call me kitne likhe, ye nahi). Ab `pii` = actually
    #    merged rows, `total` = is call me likhe rows.
    #    `db_total` alag se (purana global count).
    return {"pii": len(pairs), "total": total,
            "db_total": sq.detail_count() or total}


def merge_bags(records, data_dir):
    """records: {bag_tracking_id: raw bag record} -> merge into bags.json."""
    records = records or {}
    if not records:
        return {"bags": 0, "new": 0, "updated": 0}
    bp = os.path.join(data_dir, "bags.json")
    with _write_lock, _FileLock(bp):
        old = _read_strict(bp)
        if old is None:
            raise IOError("could not read %s - refusing to overwrite it" % bp)
        rows = list(old.get("bags") or [])
        idx = {}
        for i, r in enumerate(rows):
            bid = str(r.get("bag_tracking_id") or r.get("bag_id") or
                      "").strip()
            if bid:
                idx[bid] = i
                idx[bid.upper()] = i
        added = 0
        updated = 0
        new_ids = []
        for raw_bid in sorted(records):
            b = records[raw_bid] or {}
            bid = str(raw_bid or b.get("bag_tracking_id") or
                      b.get("bag_id") or "").strip()
            if not bid:
                continue
            incoming = bagdata.normalize_bag_record(b, bid)
            incoming_sids = bagdata.shipment_ids(incoming)
            row_i = idx.get(bid, idx.get(bid.upper()))
            if row_i is not None:
                # Never destroy a previously known bag -> shipment mapping.
                # A later/partial TMS response can omit the list or use a
                # different key; the old links remain useful and safe.
                row = dict(rows[row_i] or {})
                old_sids = bagdata.shipment_ids(row)
                sids = []
                seen = set()
                for sid in old_sids + incoming_sids:
                    key = str(sid).strip().upper()
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    sids.append(sid)
                for key in ("bag_status", "consignment_id",
                            "source_hub_name", "destination_hub_name",
                            "current_hub_name", "bag_receive_time"):
                    value = incoming.get(key)
                    if value not in (None, ""):
                        row[key] = value
                row["bag_tracking_id"] = bid
                row["shipment_ids"] = sids
                row["shipment_count"] = len(sids)
                rows[row_i] = row
                updated += 1
            else:
                row = {
                    "bag_tracking_id": bid,
                    "bag_status": incoming.get("bag_status"),
                    "shipment_count": len(incoming_sids),
                    "consignment_id": incoming.get("consignment_id"),
                    "source_hub_name": incoming.get("source_hub_name"),
                    "destination_hub_name": incoming.get("destination_hub_name"),
                    "current_hub_name": incoming.get("current_hub_name"),
                    "bag_receive_time": incoming.get("bag_receive_time"),
                    "shipment_ids": incoming_sids,
                }
                idx[bid] = len(rows)
                idx[bid.upper()] = len(rows)
                rows.append(row)
                added += 1
                new_ids.append(bid)
        index = {}
        for r in rows:
            bid = r.get("bag_tracking_id")
            for s in bagdata.shipment_ids(r):
                for key in (s, str(s).strip().upper()):
                    linked = index.setdefault(key, [])
                    if bid not in linked:
                        linked.append(bid)
        unique_count = len({str(s).strip().upper()
                            for r in rows
                            for s in bagdata.shipment_ids(r)})
        _write_compact(bp, {"generated": isttime.stamp(),
                             "count": len(rows),
                             "unique_shipments": unique_count,
                             "bags": _sanitize_public(rows), "index": index})
    # ── AUTO-PUSH: nayi bag IDs Google Sheet (ALL_BAG_IDS) me bhejo ─────
    # ⚠️ (08-Dec) user: "jab bhi new ID aayegi bag ID vo Google Sheet me
    #    bhejna hai". Ye NON-BLOCKING hai - background thread push karti
    #    hai (ingest fast rahega).
    if new_ids:
        try:
            from core import allbagids
            allbagids.note_new(new_ids)
        except Exception:
            pass
    return {"bags": len(rows), "new": added, "updated": updated,
            "shipments": unique_count}


def merge_bridge(bridge_map, data_dir):
    """bridge_map: {tracking_id: {bridge, pin, source, at}} -> private file.

    ⚠️ (08-Dec) HAR record me `date` (IST) bhi save hota hai - day-scoped
       bridge rule: raat 12 baje (IST midnight) purana bridge expire ho
       jata hai. Bina date ke stale bridge "already have" count hokar
       naye din ke bridge fetch ko SKIP kar deta tha (delivery boy ko
       expired number mil raha tha).
    """
    bridge_map = bridge_map or {}
    if not bridge_map:
        return 0
    p = os.path.join(paths.PRIVATE_DIR, "bridge.json")
    # ⚠️ (09-Dec) BUG FIX: ye read-modify-write pehle UNLOCKED tha.
    #    Do writer (bridgebulk + advance) parallel chalte hain to dono
    #    same "old" read karte hain aur last os.replace jeet jata hai -
    #    pehle writer ke bridge numbers DISK se GAYAB ho jate hain
    #    (delivery boy ko number nahi milta, dobara fetch hota hai).
    #    merge_bags jaisa hi pattern (write_lock + FileLock) use karo.
    with _write_lock, _FileLock(p):
        # ⚠️ (09-Dec) BUG FIX: pehle `_read(p, {})` use hota tha jo
        #    CORRUPT/truncated file ko `{}` bana deta tha - phir write
        #    se SAARE purane bridge numbers DESTROY ho jate the.
        #    `_read_strict` None return karta hai corrupt file par -
        #    hum tab overwrite hi nahi karte (merge_bags jaisa).
        _cur = _read_strict(p)
        if _cur is None:
            print("[INGEST] bridge.json corrupt - naye bridge merge nahi "
                  "kiye (purane data bacha rahega)", flush=True)
            return 0
        old = (_cur or {}).get("bridge") or {}
        # Strict day scope: the write time is authoritative.  Never preserve
        # a caller supplied stale/future date.
        for _sid, _rec in bridge_map.items():
            _r = bridgevalid.stamp(_rec)
            old[_sid] = _r
        _write_json(p, {"updated": isttime.stamp(),
                        "count": len(old), "bridge": old}, indent=1)
    return len(bridge_map)


def _bridge_date_ist():
    """Aaj ki date - IST (canonical helper, no UTC fallback)."""
    return bridgevalid.today()


def read_bridge(data_dir=None):
    """Currently valid shipment bridges (strict current-IST-day view).

    Read-time filtering is authoritative: stale, undated and future-dated
    records never leave this function, regardless of caller-side checks.
    """
    p = os.path.join(paths.PRIVATE_DIR, "bridge.json")
    raw = (_read(p, {}) or {}).get("bridge") or {}
    return bridgevalid.active_map(raw)
