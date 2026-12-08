"""DATA PURGE - tracking-ID prefix ke hisaab se data DELETE karna.

Prefix exclusion sirf **hide** karta hai (data disk pe rehta hai). Ye
module **delete** karta hai - admin ke confirm karne par:

    data/shipments.json          shipment rows
    data/items.json              item rows
    data/bags.json               bag ke andar se shipment IDs
    data/meta.json               counts recalculate
    private/detail_pii.json      customer contact (PII)
    private/bridge.json          bridge numbers
    private/lead_status.json     lead statuses
    private/calls.json           call log
    private/assignments.json     delivery boy / telecaller assignment

Safety:
  * prefix kam se kam 2 character ka hona chahiye
  * caller ko wo prefix exactly type karna padta hai (confirm field)
  * delete hue tracking IDs ek PRIVATE backup file me likh diye jate hain
    (private/purged_<timestamp>.txt) - wapas import kar sakte ho
"""
import json
import os
import shutil
import threading
import time

try:
    from core import ingest, leads, ops, paths, sq, store
except ImportError:                     # direct module import
    from . import ingest, leads, ops, paths, sq, store  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
DATA_DIR = paths.DATA_DIR

_lock = threading.Lock()

MIN_PREFIX = 2


# ── helpers ──────────────────────────────────────────────────────────────
def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data, compact=False):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # unique tmp file (do writers ek hi ".tmp" par likhte to corrupt hota)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                if compact:
                    json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
                else:
                    json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        return True
    except Exception:
        return False


def normalise_prefix(raw):
    """Prefix / 4th-char rule ko clean form me lao.

    Accepts:
      "FMPC"                -> exact prefix
      "FMPC, FMPP"          -> multiple prefixes
      "pos4=P"              -> 4th character rule
    """
    prefixes = []
    pos4 = []
    if raw is None:
        return prefixes, pos4
    text = str(raw)
    for part in text.replace(";", ",").replace("\n", ",").split(","):
        t = part.strip().upper()
        if not t:
            continue
        if t.startswith("POS4=") or t.startswith("4TH="):
            ch = t.split("=", 1)[1].strip()[:1]
            if ch and ch not in pos4:
                pos4.append(ch)
            continue
        if t.startswith("POS4") and len(t) > 4:
            ch = t[4:].strip()[:1]
            if ch and ch not in pos4:
                pos4.append(ch)
            continue
        if t not in prefixes:
            prefixes.append(t)
    return prefixes, pos4


def _matcher(prefixes, pos4):
    """(fn) - tracking ID match karta hai ya nahi."""
    def m(sid):
        s = str(sid or "").strip().upper()
        if not s:
            return False
        for p in prefixes:
            if p and s.startswith(p):
                return True
        for ch in pos4:
            if ch and len(s) >= 4 and s[3] == ch:
                return True
        return False
    return m


def _match_ids(prefixes, pos4, ids):
    m = _matcher(prefixes, pos4)
    return [i for i in ids if m(i)]


# ── preview ──────────────────────────────────────────────────────────────
def preview(prefix=None, pos4=None):
    """Kitna data delete hoga - counts (kuch delete nahi hota)."""
    prefixes, p4 = normalise_prefix(prefix)
    if pos4:
        for ch in str(pos4).replace(",", " ").split():
            c = ch.strip().upper()[:1]
            if c and c not in p4:
                p4.append(c)
    if not prefixes and not p4:
        return {"ok": False, "error": "Enter a prefix or a 4th-character rule"}
    m = _matcher(prefixes, p4)

    store.load()
    st = store.load()
    ship_ids = [sid for sid in sq.shipment_ids() if m(sid)]
    item_ids = [i for i in sq.item_shipment_ids() if m(i)]
    detail = [k for k in sq.detail_ids() if m(k)]
    bags_hit = 0
    bag_links = 0
    bags = st["bags"] or []
    for b in bags:
        sids = b.get("shipment_ids") or []
        hit = [x for x in sids if m(x)]
        if hit:
            bags_hit += 1
            bag_links += len(hit)
    try:
        assignments = leads.assignments()
    except Exception:
        assignments = {}
    assign_hit = [k for k in assignments if m(k)]
    try:
        statuses = ops.status_map()
    except Exception:
        statuses = {}
    status_hit = [k for k in statuses if m(k)]
    try:
        calls = ops.calls_map()
    except Exception:
        calls = {}
    call_hit = [k for k in calls if m(k)]
    call_rows = sum(len(v) for k, v in calls.items() if m(k))
    try:
        bridges = ingest.read_bridge(store.DATA_DIR)
    except Exception:
        bridges = {}
    bridge_hit = [k for k in bridges if m(k)]

    total_ship = sq.shipment_count()
    return {
        "ok": True,
        "prefixes": prefixes,
        "pos4": p4,
        "shipments": len(ship_ids),
        "shipments_total": total_ship,
        "shipments_remaining": max(0, total_ship - len(ship_ids)),
        "items": len(item_ids),
        "detail_pii": len(detail),
        "bags": bags_hit,
        "bag_links": bag_links,
        "assignments": len(assign_hit),
        "lead_status": len(status_hit),
        "calls": call_rows,
        "bridge": len(bridge_hit),
        "total_records": (len(ship_ids) + len(item_ids) + len(detail)
                          + len(assign_hit) + len(status_hit) + call_rows
                          + len(bridge_hit) + bag_links),
        "sample": sorted(ship_ids[:12]),
    }


# ── purge ────────────────────────────────────────────────────────────────
def purge(prefix=None, pos4=None, confirm="", backup=True):
    """Prefix ke hisaab se data DELETE karo.

    `confirm` me user ko wo prefix EXACTLY type karna hoga (safety).
    """
    prefixes, p4 = normalise_prefix(prefix)
    if pos4:
        for ch in str(pos4).replace(",", " ").split():
            c = ch.strip().upper()[:1]
            if c and c not in p4:
                p4.append(c)
    if not prefixes and not p4:
        return {"ok": False, "error": "Enter a prefix or a 4th-character rule"}
    if any(len(p) < MIN_PREFIX for p in prefixes):
        return {"ok": False,
                "error": "Prefix must be at least %d characters"
                         % MIN_PREFIX}
    want = str(confirm or "").strip().upper()
    expect = ",".join(prefixes) if prefixes else "POS4=" + ",".join(p4)
    if want != expect:
        return {"ok": False,
                "error": "Type %s exactly to confirm the delete" % expect}

    with _lock:
        m = _matcher(prefixes, p4)
        out = {"ok": True, "prefixes": prefixes, "pos4": p4,
               "deleted": {}, "backup": ""}

        # 1) shipments + items (SQLite se delete)
        rows = [sid for sid in sq.shipment_ids() if m(sid)]
        gone_ship = 0
        gone_items = 0
        if rows:
            r = sq.delete_shipment_ids(rows)
            gone_ship = r.get("shipments", 0)
            gone_items = r.get("items", 0)
        try:
            from core import store as _store
            _store.clear_cache()
        except Exception:
            pass

        # 2) bags - shipment IDs hatao, khaali bag hatao
        bp = os.path.join(DATA_DIR, "bags.json")
        bag_doc = _read(bp, {}) or {}
        bags = list(bag_doc.get("bags") or [])
        keep_bags = []
        gone_links = 0
        gone_bags = 0
        for b in bags:
            sids = list(b.get("shipment_ids") or [])
            keep_sids = [x for x in sids if not m(x)]
            gone_links += len(sids) - len(keep_sids)
            if len(keep_sids) == len(sids):
                keep_bags.append(b)
                continue
            if not keep_sids:
                gone_bags += 1
                continue
            b["shipment_ids"] = keep_sids
            b["shipment_count"] = len(keep_sids)
            keep_bags.append(b)
        if gone_links:
            index = {}
            for b in keep_bags:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            bag_doc["bags"] = keep_bags
            bag_doc["index"] = index
            bag_doc["count"] = len(keep_bags)
            bag_doc["unique_shipments"] = len(index)
            bag_doc["generated"] = _stamp()
            _write_json(bp, bag_doc, compact=True)

        # 3) private files
        gone_detail = 0
        det_ids = [k for k in sq.detail_ids() if m(k)]
        if det_ids:
            gone_detail = sq.delete_detail_ids(det_ids)
        # legacy JSON PII file (pehle ka format) - wahi saaf karo
        try:
            gone_detail += _purge_map(
                os.path.join(PRIVATE_DIR, "detail_pii.json"), "detail", m)
        except Exception:
            pass
        gone_bridge = _purge_map(os.path.join(PRIVATE_DIR, "bridge.json"),
                                 "bridge", m)
        gone_status = _purge_map(os.path.join(PRIVATE_DIR, "lead_status.json"),
                                 "status", m)
        gone_assign = _purge_map(os.path.join(PRIVATE_DIR, "assignments.json"),
                                  "assignments", m)
        gone_calls, gone_call_rows = _purge_calls(
            os.path.join(PRIVATE_DIR, "calls.json"), m)

        # 4) meta recalculate (SQLite se)
        meta = sq.meta_stats()
        meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
        _write_json(os.path.join(DATA_DIR, "meta.json"), meta)

        # 5) backup of deleted IDs
        deleted_ids = list(rows)
        if backup and deleted_ids:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(x for x in deleted_ids if x)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""

        out["deleted"] = {
            "shipments": gone_ship,
            "items": gone_items,
            "bags": gone_bags,
            "bag_links": gone_links,
            "detail_pii": gone_detail,
            "bridge": gone_bridge,
            "lead_status": gone_status,
            "assignments": gone_assign,
            "calls": gone_call_rows,
        }
        out["remaining_shipments"] = sq.shipment_count()

        # 6) in-memory store refresh
        try:
            store.reload()
        except Exception:
            pass
        return out


def _purge_map(path, key, m):
    """{key: {id: rec}} shape wali private file se matching IDs hatao."""
    doc = _read(path, {})
    if not isinstance(doc, dict):
        return 0
    data = doc.get(key)
    if not isinstance(data, dict):
        return 0
    gone = [k for k in data if m(k)]
    if not gone:
        return 0
    for k in gone:
        data.pop(k, None)
    doc[key] = data
    doc["count"] = len(data)
    doc["updated"] = _stamp()
    _write_json(path, doc)
    return len(gone)


def _purge_calls(path, m):
    """calls.json: {calls: {id: [call,...]}} - matching IDs hatao."""
    doc = _read(path, {})
    if not isinstance(doc, dict):
        return 0, 0
    data = doc.get("calls")
    if not isinstance(data, dict):
        return 0, 0
    gone = [k for k in data if m(k)]
    rows = sum(len(data.get(k) or []) for k in gone)
    if not gone:
        return 0, 0
    for k in gone:
        data.pop(k, None)
    doc["calls"] = data
    doc["count"] = sum(len(v) for v in data.values())
    doc["updated"] = _stamp()
    _write_json(path, doc)
    return len(gone), rows


# ── BAG DELETE (bag record + uske shipment links) ───────────────────────
def preview_bags(ids):
    """Ye kya kya delete hoga - counts (kuch delete nahi hota)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No bags selected"}
    want = set(ids)
    store.load()
    st = store.load()
    bags = st["bags"] or []
    hit = [b for b in bags if b.get("bag_tracking_id") in want]
    links = sum(len(b.get("shipment_ids") or []) for b in hit)
    return {
        "ok": True, "requested": len(ids),
        "bags": len(hit), "bags_total": len(bags),
        "bag_links": links,
        "total_records": len(hit) + links,
        "sample": sorted(b.get("bag_tracking_id") for b in hit[:12]),
    }


def purge_bags(ids, confirm=False, backup=True):
    """Ye EXACT bags delete karo (bag record + shipment links)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No bags selected"}
    if not confirm or str(confirm).strip().upper() != "DELETE":
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d bag(s)"
                         % len(ids)}
    want = set(ids)
    with _lock:
        bp = os.path.join(DATA_DIR, "bags.json")
        doc = _read(bp, {}) or {}
        bags = list(doc.get("bags") or [])
        keep = [b for b in bags if b.get("bag_tracking_id") not in want]
        gone = len(bags) - len(keep)
        links = sum(len(b.get("shipment_ids") or [])
                    for b in bags if b.get("bag_tracking_id") in want)
        if gone:
            index = {}
            for b in keep:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            doc["bags"] = keep
            doc["index"] = index
            doc["count"] = len(keep)
            doc["unique_shipments"] = len(index)
            doc["generated"] = _stamp()
            _write_json(bp, doc, compact=True)
        out = {"ok": True, "deleted": {"bags": gone, "bag_links": links},
               "remaining_bags": len(keep), "backup": ""}
        if backup and gone:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_bags_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(
                        b.get("bag_tracking_id") for b in bags
                        if b.get("bag_tracking_id") in want)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""
        try:
            store.reload()
        except Exception:
            pass
        return out


# ── HIDDEN (EXCLUDED) DATA DELETE (08-Dec) ───────────────────────────────
# Exclusions menu me jo data HIDDEN hai (prefix / 4th-char / status / RTO
# rule se) usko ab DELETE bhi kar sakte ho - permanently.
#
#   preview_hidden()   -> kitna data delete hoga (counts)
#   purge_hidden(...)  -> actual delete (confirm = "DELETE")
#
# Bade delete background thread me chalti hai (2-3 lakh rows hote hain
# to request timeout ho jata hai) - status `job_status()` se dekho.
_JOB = {"state": "idle", "started": "", "finished": "", "deleted": {},
        "error": "", "ids": 0, "running": False}


def hidden_ids():
    """Current exclusion rules se HIDDEN tracking IDs.

    Shipments table + items table dono se (orphan items bhi cover hote
    hain - jinke shipment row nahi hai).
    """
    from core import store as _store
    ids = set()
    w, p = _store._legacy_exclusion_sql("shipments")
    if w:
        try:
            for sid in sq.shipment_ids(w, p):
                if sid:
                    ids.add(sid)
        except Exception:
            pass
    iw, ip = _store._legacy_exclusion_sql("items")
    if iw:
        try:
            conn = sq.connect(sq.DB_FILE)
            for r in conn.execute("SELECT DISTINCT shipment_id FROM items "
                                  "WHERE " + iw, list(ip)):
                if r[0]:
                    ids.add(r[0])
        except Exception:
            pass
    return sorted(ids)


def preview_hidden():
    """Exclusion rules se hidden data ka preview (kuch delete nahi hota)."""
    ids = hidden_ids()
    if not ids:
        return {"ok": False,
                "error": "Nothing is excluded right now (no hidden data)"}
    r = preview_ids(ids)
    if r.get("ok"):
        r["mode"] = "hidden"
        r["rules"] = {
            "prefixes": store.excluded_prefixes(),
            "pos4": store.excluded_pos4(),
            "statuses": store.excluded_statuses(),
            "exclude_rto": store.exclude_rto()}
    return r


def job_status():
    """Last hidden-delete job ka status."""
    return dict(_JOB)


def _run_hidden_job(ids):
    try:
        r = purge_ids(ids, confirm="DELETE", backup=True)
        _JOB.update({"state": "done" if r.get("ok") else "failed",
                     "finished": _stamp(), "deleted": r.get("deleted") or {},
                     "error": r.get("error") or "", "ids": len(ids)})
    except Exception as e:
        _JOB.update({"state": "failed", "finished": _stamp(),
                     "error": "%s: %s" % (type(e).__name__, e)})
    finally:
        _JOB["running"] = False


def purge_hidden(confirm=False, backup=True, background=None):
    """Hidden (excluded) data sab DELETE karo - confirm='DELETE'.

    Chhota delete (5,000 se kam IDs) turant ho jata hai; bada delete
    background thread me chalta hai (status: job_status()).
    """
    ids = hidden_ids()
    if not ids:
        return {"ok": False,
                "error": "Nothing is excluded right now (no hidden data)"}
    if str(confirm or "").strip().upper() != "DELETE":
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d hidden "
                         "tracking ID(s)" % len(ids)}
    if _JOB.get("running"):
        return {"ok": False, "error": "A delete job is already running",
                "job": job_status()}
    if background is None:
        background = len(ids) > 5000
    if not background:
        _JOB.update({"state": "running", "started": _stamp(), "finished": "",
                     "deleted": {}, "error": "", "ids": len(ids),
                     "running": True})
        try:
            r = purge_ids(ids, confirm="DELETE", backup=backup)
        finally:
            _JOB["running"] = False
        _JOB.update({"state": "done" if r.get("ok") else "failed",
                     "finished": _stamp(), "deleted": r.get("deleted") or {},
                     "error": r.get("error") or ""})
        return r
    _JOB.update({"state": "running", "started": _stamp(), "finished": "",
                 "deleted": {}, "error": "", "ids": len(ids), "running": True})
    t = threading.Thread(target=_run_hidden_job, args=(ids,), daemon=True)
    t.start()
    return {"ok": True, "started": True, "ids": len(ids),
            "hint": "Delete chal raha hai - status /api/exclusions/purge/status",
            "job": job_status()}


# ── EXACT ID DELETE (list se selected tracking IDs) ─────────────────────
def preview_ids(ids):
    """Ye kya kya delete hoga - counts (kuch delete nahi hota)."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No tracking IDs selected"}
    want = set(ids)
    m = lambda sid: sid in want
    store.load()
    st = store.load()
    shipments = [sid for sid in sq.shipment_ids() if m(sid)]
    item_ids = [i for i in sq.item_shipment_ids() if m(i)]
    detail = [k for k in sq.detail_ids() if m(k)]
    bag_links = 0
    bags_hit = 0
    for b in st["bags"] or []:
        hit = [x for x in (b.get("shipment_ids") or []) if m(x)]
        if hit:
            bags_hit += 1
            bag_links += len(hit)
    try:
        assignments = leads.assignments()
    except Exception:
        assignments = {}
    assign_hit = [k for k in assignments if m(k)]
    try:
        statuses = ops.status_map()
    except Exception:
        statuses = {}
    status_hit = [k for k in statuses if m(k)]
    try:
        calls = ops.calls_map()
    except Exception:
        calls = {}
    call_rows = sum(len(v) for k, v in calls.items() if m(k))
    try:
        bridges = ingest.read_bridge(store.DATA_DIR)
    except Exception:
        bridges = {}
    bridge_hit = [k for k in bridges if m(k)]
    return {
        "ok": True, "requested": len(ids),
        "shipments": len(shipments),
        "shipments_total": sq.shipment_count(),
        "items": len(item_ids), "detail_pii": len(detail),
        "bags": bags_hit, "bag_links": bag_links,
        "assignments": len(assign_hit), "lead_status": len(status_hit),
        "calls": call_rows, "bridge": len(bridge_hit),
        "total_records": (len(shipments) + len(item_ids) + len(detail)
                          + len(assign_hit) + len(status_hit) + call_rows
                          + len(bridge_hit) + bag_links),
        "sample": sorted(shipments[:12]),
    }


def purge_ids(ids, confirm=False, backup=True):
    """Ye EXACT tracking IDs sab data se delete karo."""
    ids = [str(i or "").strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return {"ok": False, "error": "No tracking IDs selected"}
    if not confirm:
        return {"ok": False,
                "error": "Type DELETE to confirm the delete of %d tracking ID(s)"
                         % len(ids)}
    if str(confirm).strip().upper() != "DELETE":
        return {"ok": False, "error": "Type DELETE exactly to confirm"}
    want = set(ids)
    m = lambda sid: sid in want
    with _lock:
        out = {"ok": True, "deleted": {}, "backup": "", "ids": len(ids)}
        rows = [sid for sid in sq.shipment_ids() if m(sid)]
        gone_ship = 0
        gone_items = 0
        if rows:
            r = sq.delete_shipment_ids(rows)
            gone_ship = r.get("shipments", 0)
            gone_items = r.get("items", 0)
        try:
            from core import store as _store
            _store.clear_cache()
        except Exception:
            pass

        bp = os.path.join(DATA_DIR, "bags.json")
        bag_doc = _read(bp, {}) or {}
        bags = list(bag_doc.get("bags") or [])
        keep_bags = []
        gone_links = 0
        gone_bags = 0
        for b in bags:
            sids = list(b.get("shipment_ids") or [])
            keep_sids = [x for x in sids if not m(x)]
            gone_links += len(sids) - len(keep_sids)
            if len(keep_sids) == len(sids):
                keep_bags.append(b)
                continue
            if not keep_sids:
                gone_bags += 1
                continue
            b["shipment_ids"] = keep_sids
            b["shipment_count"] = len(keep_sids)
            keep_bags.append(b)
        if gone_links:
            index = {}
            for b in keep_bags:
                for s in (b.get("shipment_ids") or []):
                    index.setdefault(s, []).append(b.get("bag_tracking_id"))
            bag_doc["bags"] = keep_bags
            bag_doc["index"] = index
            bag_doc["count"] = len(keep_bags)
            bag_doc["unique_shipments"] = len(index)
            bag_doc["generated"] = _stamp()
            _write_json(bp, bag_doc, compact=True)

        gone_detail = 0
        det_ids = [k for k in sq.detail_ids() if m(k)]
        if det_ids:
            gone_detail = sq.delete_detail_ids(det_ids)
        try:
            gone_detail += _purge_map(
                os.path.join(PRIVATE_DIR, "detail_pii.json"), "detail", m)
        except Exception:
            pass
        gone_bridge = _purge_map(os.path.join(PRIVATE_DIR, "bridge.json"),
                                 "bridge", m)
        gone_status = _purge_map(os.path.join(PRIVATE_DIR, "lead_status.json"),
                                 "status", m)
        gone_assign = _purge_map(os.path.join(PRIVATE_DIR, "assignments.json"),
                                  "assignments", m)
        gone_calls, gone_call_rows = _purge_calls(
            os.path.join(PRIVATE_DIR, "calls.json"), m)

        meta = sq.meta_stats()
        meta.setdefault("source", "TMS multi-track (bulk search) via VPN relay tunnel")
        _write_json(os.path.join(DATA_DIR, "meta.json"), meta)
        _SKIP_META_BLOCK = True

        deleted_ids = list(rows)
        if backup and deleted_ids:
            ts = time.strftime("%Y%m%d_%H%M%S")
            bpath = os.path.join(PRIVATE_DIR, "purged_%s.txt" % ts)
            try:
                os.makedirs(PRIVATE_DIR, exist_ok=True)
                with open(bpath, "w", encoding="utf-8") as f:
                    f.write("\n".join(sorted(x for x in deleted_ids if x)))
                out["backup"] = bpath
            except Exception:
                out["backup"] = ""

        out["deleted"] = {
            "shipments": gone_ship, "items": gone_items, "bags": gone_bags,
            "bag_links": gone_links, "detail_pii": gone_detail,
            "bridge": gone_bridge, "lead_status": gone_status,
            "assignments": gone_assign, "calls": gone_call_rows,
        }
        out["remaining_shipments"] = sq.shipment_count()
        try:
            store.reload()
        except Exception:
            pass
        return out
