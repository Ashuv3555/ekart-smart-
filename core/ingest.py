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
    from core import paths, sq
except ImportError:                     # direct module import
    from . import paths, sq  # type: ignore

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
    """Cross-process file lock (POSIX) - safe fallback on Windows."""

    def __init__(self, path):
        self.path = path + ".lock"
        self.fh = None

    def __enter__(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        except Exception:
            pass
        try:
            self.fh = open(self.path, "a+")
            try:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
            except Exception:
                pass
        except Exception:
            self.fh = None
        return self

    def __exit__(self, *a):
        if self.fh:
            try:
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
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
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

    mt = {"shipments": records, "ids": sorted(records.keys())}
    new_rows = build_shipments(mt)
    new_items = build_items(mt)

    # public data se txn id + PII hata do
    _sanitize_public(new_rows)
    # hub rule: MPHub wale shipment "Marked RTO" ho jaate hain
    for r in new_rows:
        sq.apply_status_rules(r)

    res = sq.upsert_shipments(new_rows)
    sq.upsert_items(new_items)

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
    det_new = build_detail({"results": records})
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
    return {"shipments": meta["total"], "items": sq.item_count(),
            "new": res.get("new", 0), "updated": res.get("updated", 0),
            "pii": pii}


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
    """
    from tools.build_data import build_detail
    records = records or {}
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
    return {"pii": len(det_new), "total": sq.detail_count() or total}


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
        idx = {r.get("bag_tracking_id"): i for i, r in enumerate(rows)}
        added = 0
        updated = 0
        for bid in sorted(records):
            b = records[bid]
            sids = b.get("shipment_ids") or []
            row = {
                "bag_tracking_id": bid,
                "bag_status": b.get("bag_status"),
                "shipment_count": len(sids),
                "consignment_id": b.get("consignment_id"),
                "source_hub_name": b.get("source_hub_name"),
                "destination_hub_name": b.get("destination_hub_name"),
                "current_hub_name": b.get("current_hub_name"),
                "bag_receive_time": b.get("bag_receive_time"),
                "shipment_ids": sids,
            }
            if bid in idx:
                rows[idx[bid]] = row
                updated += 1
            else:
                idx[bid] = len(rows)
                rows.append(row)
                added += 1
        index = {}
        for r in rows:
            for s in (r.get("shipment_ids") or []):
                index.setdefault(s, []).append(r.get("bag_tracking_id"))
        _write_compact(bp, {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "count": len(rows),
                             "unique_shipments": len(index),
                             "bags": _sanitize_public(rows), "index": index})
    return {"bags": len(rows), "new": added, "updated": updated,
            "shipments": len(index)}


def merge_bridge(bridge_map, data_dir):
    """bridge_map: {tracking_id: {bridge, pin, source, at}} -> private file."""
    bridge_map = bridge_map or {}
    if not bridge_map:
        return 0
    p = os.path.join(paths.PRIVATE_DIR, "bridge.json")
    old = (_read(p, {}) or {}).get("bridge") or {}
    old.update(bridge_map)
    _write_json(p, {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "count": len(old), "bridge": old}, indent=1)
    return len(bridge_map)


def read_bridge(data_dir):
    p = os.path.join(paths.PRIVATE_DIR, "bridge.json")
    return (_read(p, {}) or {}).get("bridge") or {}
