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
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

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
    """records: {tracking_id: raw TMS shipment record} -> merge into app data."""
    from tools.build_data import build_detail, build_items, build_shipments
    records = records or {}
    if not records:
        return {"shipments": 0, "items": 0, "new": 0, "updated": 0}
    sp = os.path.join(data_dir, "shipments.json")
    ip = os.path.join(data_dir, "items.json")
    mp = os.path.join(data_dir, "meta.json")

    with _write_lock, _FileLock(sp):
        old = _read_strict(sp)
        if old is None:
            # purana data padha nahi ja saka - likhna BAND (wipe ka risk)
            raise IOError("could not read %s - refusing to overwrite it"
                          % sp)
        rows = list(old.get("shipments") or [])
        idx = {r.get("shipment_id"): i for i, r in enumerate(rows)}

        mt = {"shipments": records, "ids": sorted(records.keys())}
        new_rows = build_shipments(mt)
        new_items = build_items(mt)

        added = 0
        updated = 0
        for r in new_rows:
            sid = r.get("shipment_id")
            if sid in idx:
                rows[idx[sid]] = r
                updated += 1
            else:
                idx[sid] = len(rows)
                rows.append(r)
                added += 1

        # items merge (shipment_id + item_id)
        old_items = (_read(ip, {}) or {}).get("items") or []
        key = lambda it: (it.get("shipment_id"), str(it.get("item_id")))
        okeys = {key(it): i for i, it in enumerate(old_items)}
        for it in new_items:
            k = key(it)
            if k in okeys:
                old_items[okeys[k]] = it
            else:
                okeys[k] = len(old_items)
                old_items.append(it)

        # safety: merge kabhi rows kam nahi karta
        if len(rows) < len(old.get("shipments") or []):
            raise IOError("merge would reduce the shipment data - aborted")

        _write_compact(sp, {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "count": len(rows),
                             "shipments": _sanitize_public(rows)})
        _write_compact(ip, {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "count": len(old_items), "items": old_items})

        meta = _recalc_meta(rows, _read(mp, {}) or {})
        meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
        _write_json(mp, meta, indent=1)

    # PII detail (private folder - web root ke bahar ho sakta hai)
    det_path = os.path.join(paths.PRIVATE_DIR, "detail_pii.json")
    with _write_lock, _FileLock(det_path):
        det_old = (_read(det_path, {}) or {}).get("detail") or {}
        det_new = build_detail({"results": records})
    # ⚠️ PII ko kabhi null se replace mat karo. Kabhi-kabhi TMS ek shipment
    # ke liye khaali customer_info bhej deta hai - usse purana (asli) naam,
    # address aur pincode gayab ho jaata tha. Ab sirf khaali fields bhare
    # jaate hain, bharne wale fields naye data se update hote hain.
    # ⚠️ Memory: 19k+ rows me har None field RAM jata hai - sirf filled
    # fields rakhte hain (khaali key ka matlab "data nahi mila").
    with _write_lock, _FileLock(det_path):
        for sid, rec in det_new.items():
            clean = {k: v for k, v in rec.items() if v not in (None, "", [], {})}
            clean.pop("shipment_id", None)
            if not clean:
                # bilkul khaali record - entry banao hi nahi (multi-track me
                # customer_info nahi aata, to 19k khali rows bante)
                continue
            cur = dict(det_old.get(sid) or {})
            for k, v in clean.items():
                if k in ("events", "attributes"):
                    cur[k] = v or cur.get(k) or []
                else:
                    cur[k] = v
            cur.setdefault("shipment_id", sid)
            det_old[sid] = cur
        if det_old:
            _write_json(det_path, {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                                   "count": len(det_old), "detail": det_old},
                        indent=1)
    try:
        paths.trim_memory()
    except Exception:
        pass
    return {"shipments": len(rows), "items": len(old_items),
            "new": added, "updated": updated,
            "pii": len(det_new)}


def merge_details(records, data_dir=None, compact=False):
    """Per-ID detail records -> PRIVATE PII file (public rows nahi chhunte).

    `compact=True` se events/attributes chhute hain (bulk pull me ~19k IDs
    ke liye memory bachane ke liye) - customer contact block poora rehta hai.

    Purana data kabhi overwrite nahi hota: khaali field ka purana value
    (naam / address / pincode) bacha rehta hai.
    """
    from tools.build_data import build_detail
    records = records or {}
    if not records:
        return {"pii": 0, "total": 0}
    det_path = os.path.join(paths.PRIVATE_DIR, "detail_pii.json")
    with _write_lock, _FileLock(det_path):
        det_old = (_read(det_path, {}) or {}).get("detail") or {}
        det_new = build_detail({"results": records})
        for sid, rec in det_new.items():
            if compact:
                rec.pop("events", None)
                rec.pop("attributes", None)
            # sirf filled fields rakho (memory + file size dono bache)
            clean = {k: v for k, v in rec.items() if v not in (None, "", [], {})}
            clean.pop("shipment_id", None)
            cur = dict(det_old.get(sid) or {})
            if not clean:
                if cur:
                    continue                  # naya khaali data purana mat mare
                continue                      # khaali entry mat banao
            for k, v in clean.items():
                cur[k] = v
            cur.setdefault("shipment_id", sid)
            det_old[sid] = cur
        if det_old:
            _write_json(det_path, {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                                   "count": len(det_old), "detail": det_old},
                        indent=1)
    try:
        paths.trim_memory()
    except Exception:
        pass
    return {"pii": len(det_new), "total": len(det_old)}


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
